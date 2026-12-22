"""LLM backends.

OpenAICompatBackend talks to any OpenAI-compatible server: Ollama, LM Studio,
llama.cpp's llama-server, vLLM, or OpenRouter. It sends the native tools array
and also accepts a tool call written as JSON in plain text, which is what many
small local models do.
"""
from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .agent_types import ToolCall
from .tool_specs import SPECS_BY_NAME, ToolSpec

# OpenRouter: a hosted OpenAI-compatible gateway, used only when the user opts into
# cloud reasoning. The helpers below back the one-paste GUI key flow (validate, then
# list models). They are reached only from the explicit OpenRouter setup paths.
OPENROUTER_API = "https://openrouter.ai/api/v1"
OPENROUTER_DEFAULT_MODEL = "qwen/qwen3-235b-a22b-2507"


def _openrouter_get(path: str, key: str, timeout: float = 10) -> Any:
    req = urllib.request.Request(OPENROUTER_API + path)
    key = (key or "").strip()
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    req.add_header("X-Title", "Parachute")
    with urllib.request.build_opener().open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def validate_openrouter_key(key: str, timeout: float = 10) -> Dict[str, Any]:
    """Check an OpenRouter key live against GET /key. Returns a dict the GUI shows as is:
    {"ok": True, "label", "limit_remaining", "is_free_tier"} or {"ok": False, "error"}."""
    key = (key or "").strip()
    if not key:
        return {"ok": False, "error": "Paste your OpenRouter key first."}
    if not key.startswith("sk-or-"):
        return {"ok": False, "error": "That is not an OpenRouter key (they start with sk-or-). "
                                      "Create one at openrouter.ai/keys."}
    try:
        data = _openrouter_get("/key", key, timeout)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        if e.code in (401, 403):
            return {"ok": False, "error": "OpenRouter rejected that key. Check it, or create a new one at openrouter.ai/keys."}
        if e.code == 402:
            return {"ok": False, "error": "That key is out of credit. Add some at openrouter.ai, then try again."}
        return {"ok": False, "error": f"OpenRouter returned an error ({e.code}). {detail}".strip()}
    except (urllib.error.URLError, socket.timeout, TimeoutError):
        return {"ok": False, "error": "Could not reach openrouter.ai. Check your internet connection and try again."}
    except ValueError:
        return {"ok": False, "error": "OpenRouter sent a response that was not JSON. Try again."}
    d = data.get("data", data) if isinstance(data, dict) else {}
    d = d if isinstance(d, dict) else {}
    return {"ok": True, "label": d.get("label") or "", "limit_remaining": d.get("limit_remaining"),
            "is_free_tier": bool(d.get("is_free_tier"))}


def openrouter_models(key: str = "", tools_only: bool = True, timeout: float = 10) -> List[Dict[str, Any]]:
    """Models for the GUI picker as [{"id", "name", "prompt_price"}]. Tool-capable only by
    default, because the agent needs tool calling. Best effort: returns [] on any failure."""
    path = "/models" + ("?supported_parameters=tools" if tools_only else "")
    try:
        data = _openrouter_get(path, key, timeout)
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for m in (data.get("data") or []):
        mid = (m.get("id") or "").strip()
        if not mid or mid.startswith("~"):  # skip rolling aliases; the picker wants pinnable ids
            continue
        pricing = m.get("pricing") or {}
        out.append({"id": mid, "name": m.get("name") or mid, "prompt_price": pricing.get("prompt")})
    out.sort(key=lambda x: x["id"])
    return out


class LlmError(Exception):
    """Failure the user can act on; message is shown as is."""


@dataclass
class LlmReply:
    calls: List[ToolCall] = field(default_factory=list)
    text: str = ""
    parse_failure: bool = False
    assistant_message: Dict[str, Any] = field(default_factory=dict)
    native: bool = False
    latency_ms: float = 0.0


def openai_tools(specs: List[ToolSpec]) -> List[Dict[str, Any]]:
    return [{"type": "function", "function": {"name": s["name"], "description": s["description"], "parameters": s["schema"]}}
            for s in specs]


_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.S)


def strip_think(text: str) -> str:
    return _THINK.sub("", text or "").strip()


def _json_objects(text: str) -> List[Any]:
    """Every top-level JSON value embedded in text, in order."""
    out, i, dec = [], 0, json.JSONDecoder()
    while i < len(text):
        j = min([k for k in (text.find("{", i), text.find("[", i)) if k != -1], default=-1)
        if j == -1:
            break
        try:
            val, end = dec.raw_decode(text, j)
            out.append(val)
            i = end
        except ValueError:
            i = j + 1
    return out


def _call_from_obj(obj: Any) -> Optional[ToolCall]:
    if not isinstance(obj, dict):
        return None
    if "function" in obj and isinstance(obj["function"], dict):
        obj = obj["function"]
    name = obj.get("tool") or obj.get("name") or obj.get("tool_name")
    if not isinstance(name, str):
        return None
    args = obj.get("args", obj.get("arguments", obj.get("parameters", {})))
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except ValueError:
            return None
    if not isinstance(args, dict):
        return None
    return ToolCall(name.strip(), args)


def parse_text_calls(text: str) -> List[ToolCall]:
    """Tool calls written as text: {"tool": ..., "args": ...}, <tool_call> blocks,
    {"name": ..., "arguments": ...}, or a list of those."""
    calls: List[ToolCall] = []
    for val in _json_objects(text):
        items = val if isinstance(val, list) else val.get("tool_calls", [val]) if isinstance(val, dict) else []
        for item in items:
            c = _call_from_obj(item)
            if c:
                calls.append(c)
    return calls


class Backend:
    name = "base"
    destination: Optional[str] = None

    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[ToolSpec]] = None, json_mode: bool = False) -> LlmReply:
        raise NotImplementedError


class OpenAICompatBackend(Backend):
    name = "openai_compat"

    def __init__(self, base_url: str, model: str, api_key: str = "", timeout: float = 60, temperature: float = 0,
                 destination: Optional[str] = None, max_tokens: int = 1024):
        self.base_url = base_url.rstrip("/")
        self.max_tokens = max_tokens  # a cap on runaway output, well above any reply or draft
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.temperature = temperature
        self.destination = destination
        self._native_tools_ok = True
        self._json_mode_ok = True

    # -------------------------------------------------------------- http

    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        data = json.dumps(body).encode()
        req = urllib.request.Request(self.base_url + path, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        if "openrouter.ai" in self.base_url:
            req.add_header("X-Title", "Parachute")
        return self._send(req)

    def _send(self, req: urllib.request.Request) -> Dict[str, Any]:
        try:
            # Loopback must not go through a system proxy.
            handlers = [urllib.request.ProxyHandler({})] if self.destination is None else []
            opener = urllib.request.build_opener(*handlers)
            with opener.open(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:400]
            raise self._http_error(e.code, detail)
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise LlmError(f"The model took longer than {self.timeout:.0f}s. Try a smaller model or raise llm.timeout_s.")
            raise LlmError(f"Can't reach the model server at {self.base_url}. "
                           + ("Start Ollama with: brew services start ollama" if ":11434" in self.base_url else "Is it running?"))
        except (socket.timeout, TimeoutError):
            raise LlmError(f"The model took longer than {self.timeout:.0f}s. Try a smaller model or raise llm.timeout_s.")
        except ValueError:
            raise LlmError("The model server sent a reply that isn't JSON.")

    def _http_error(self, code: int, detail: str) -> LlmError:
        low = detail.lower()
        if code == 404 and "model" in low:
            hint = f" Run: ollama pull {self.model}" if ":11434" in self.base_url else ""
            return LlmError(f"Model '{self.model}' isn't available on {self.base_url}.{hint}")
        if code in (401, 403):
            return LlmError("The model server rejected the API key. Run: ./va setup-key")
        if code == 429:
            return LlmError("The model server is rate limiting requests. Wait a moment and try again.")
        if code == 402:
            return LlmError("The model provider says the account is out of credit.")
        return _HttpStatus(code, detail)

    def list_models(self) -> List[str]:
        req = urllib.request.Request(self.base_url + "/models")
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        data = self._send(req)
        return [m.get("id", "") for m in data.get("data", [])]

    # -------------------------------------------------------------- chat

    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[ToolSpec]] = None, json_mode: bool = False) -> LlmReply:
        body: Dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature, "stream": False,
                                "max_tokens": self.max_tokens}
        if tools and self._native_tools_ok:
            body["tools"] = openai_tools(tools)
            body["tool_choice"] = "auto"
        if json_mode and self._json_mode_ok:
            body["response_format"] = {"type": "json_object"}
        started = time.perf_counter()
        try:
            data = self._post("/chat/completions", body)
        except _HttpStatus as e:
            # Some servers reject tools or response_format for some models: retry once without.
            if e.code == 400 and ("tools" in body or "response_format" in body):
                if "tool" in e.detail.lower():
                    self._native_tools_ok = False
                    body.pop("tools", None)
                    body.pop("tool_choice", None)
                if "response_format" in body:
                    self._json_mode_ok = False
                    body.pop("response_format", None)
                data = self._post("/chat/completions", body)
            else:
                raise LlmError(f"Model server error {e.code}: {e.detail[:200]}")
        latency = (time.perf_counter() - started) * 1000
        return self._parse(data, latency)

    def _parse(self, data: Dict[str, Any], latency: float) -> LlmReply:
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            if isinstance(data, dict) and data.get("error"):
                raise LlmError(f"Model server error: {str(data['error'])[:200]}")
            return LlmReply(parse_failure=True, latency_ms=latency)
        reply = LlmReply(assistant_message=msg, latency_ms=latency)
        native = msg.get("tool_calls") or []
        for tc in native:
            fn = tc.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args) if args.strip() else {}
                except ValueError:
                    reply.parse_failure = True
                    continue
            reply.calls.append(ToolCall(fn.get("name", ""), args if isinstance(args, dict) else {}))
        if native:
            reply.native = True
        content = strip_think(msg.get("content") or "")
        reply.text = content
        if not reply.calls and content:
            reply.calls = parse_text_calls(content)
            if not reply.calls and ("{" in content and '"tool"' in content):
                reply.parse_failure = True
        return reply


class _HttpStatus(LlmError):
    def __init__(self, code: int, detail: str):
        super().__init__(f"HTTP {code}")
        self.code = code
        self.detail = detail


class FakeBackend(Backend):
    """CI backend: never picks a tool. Measures how much the router handles alone."""

    name = "fake"

    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[ToolSpec]] = None, json_mode: bool = False) -> LlmReply:
        if json_mode:
            return LlmReply(text="{}")
        return LlmReply(calls=[ToolCall("no_action", {})])


class ScriptedBackend(Backend):
    """Unit tests: returns queued replies in order."""

    name = "scripted"

    def __init__(self, replies: List[LlmReply]):
        self.replies = list(replies)
        self.seen: List[List[Dict[str, Any]]] = []

    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[ToolSpec]] = None, json_mode: bool = False) -> LlmReply:
        self.seen.append(json.loads(json.dumps(messages)))
        if not self.replies:
            return LlmReply(calls=[ToolCall("no_action", {})])
        return self.replies.pop(0)


def from_config(cfg: Dict[str, Any], backend: Optional[str] = None) -> Backend:
    from . import config as config_mod

    if backend == "fake":
        return FakeBackend()
    llm = cfg["llm"]
    return OpenAICompatBackend(
        base_url=llm["base_url"], model=llm["model"], api_key=config_mod.api_key(cfg),
        timeout=float(llm.get("timeout_s", 60)), temperature=float(llm.get("temperature", 0)),
        destination=config_mod.llm_destination(cfg), max_tokens=int(llm.get("max_tokens", 1024)),
    )


def ollama_keep_alive(cfg: Dict[str, Any], duration: str = "10m") -> bool:
    """Load the model (or extend its stay in memory) on an Ollama server, so the
    first command after a pause is not slowed by loading. SPEC: unload after 10
    idle minutes. A no-op for other servers."""
    base = cfg["llm"]["base_url"].rstrip("/")
    if ":11434" not in base:
        return False
    root = base[: -len("/v1")] if base.endswith("/v1") else base
    req = urllib.request.Request(root + "/api/generate", method="POST",
                                 data=json.dumps({"model": cfg["llm"]["model"], "keep_alive": duration}).encode())
    req.add_header("Content-Type", "application/json")
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=120).read()
        return True
    except Exception:
        return False


def known_tool(name: str) -> bool:
    return name in SPECS_BY_NAME
