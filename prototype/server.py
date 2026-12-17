"""Local server that Handy's post-processing calls (SPEC Phase 0).

Handy sends the transcript as an OpenAI chat completion. The server answers
at once with HANDY_MARKER (the transcription hook turns that into "paste
nothing") and runs the command on a single worker thread, so a confirmation
dialog never runs into Handy's 60 s post-processing timeout.

Security: binds to 127.0.0.1 only and rejects browser requests (any Origin
header, a non-JSON content type, or a Host other than localhost), so a web
page cannot drive the agent through DNS rebinding or a simple form POST.
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from . import config as config_mod
from . import osa
from .agent_types import AgentRunResult
from .config import HANDY_MARKER, LOG_DIR

MODEL_ID = "voice-agent"


def extract_utterance(body: Dict[str, Any]) -> str:
    """The transcript from a chat completion request, tolerant of Handy prompt
    templates other than a bare ${output}."""
    msgs = body.get("messages") or []
    text = ""
    for m in reversed(msgs):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
            text = str(c or "")
            break
    m = re.search(r"<transcript>\s*(.*?)\s*</transcript>", text, re.S)
    if m:
        return m.group(1).strip()
    m = re.search(r"\n(?:Transcript|Text):\s*\n(.*)$", text, re.S)
    if m:
        return m.group(1).strip()
    return text.strip()


def completion(content: str, model: str = MODEL_ID) -> Dict[str, Any]:
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:16],
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


class Job:
    def __init__(self, utterance: str, wait: bool):
        self.utterance = utterance
        self.done = threading.Event() if wait else None
        self.result: Optional[AgentRunResult] = None


class AgentService:
    def __init__(self, cfg: Dict[str, Any], agent: Any, notify: bool = True):
        self.cfg = cfg
        self.agent = agent
        self.notify_enabled = notify
        self.jobs: "queue.Queue[Job]" = queue.Queue(maxsize=3)
        self.busy = False
        self._recent: Dict[str, float] = {}
        self.dest = config_mod.llm_destination(cfg)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.log_path = LOG_DIR / "agent.jsonl"
        self.worker = threading.Thread(target=self._loop, name="agent-worker", daemon=True)
        self.worker.start()
        self._warm()

    def _warm(self) -> None:
        from .llm import ollama_keep_alive

        keep = str(self.cfg.get("llm", {}).get("keep_alive", "10m"))
        threading.Thread(target=ollama_keep_alive, args=(self.cfg, keep), name="warm", daemon=True).start()

    def submit(self, utterance: str, wait: bool = False) -> Optional[Job]:
        key = utterance.strip().lower()
        now = time.time()
        if not wait and key and now - self._recent.get(key, 0) < 2.0:
            return None  # duplicate delivery of the same transcript
        self._recent = {k: t for k, t in self._recent.items() if now - t < 10}
        self._recent[key] = now
        job = Job(utterance, wait)
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            self.notify("Still working on earlier commands. Try again in a moment.", problem=True)
            return None
        if self.busy and not wait:
            self.notify(f"Queued: {utterance[:60]}")
        return job

    def notify(self, message: str, problem: bool = False) -> None:
        if not self.notify_enabled:
            return
        title = "Voice Agent" + (": problem" if problem else "")
        subtitle = f"Cloud: {self.dest}" if self.dest else ""
        osa.notify(message, title, subtitle)

    def _loop(self) -> None:
        while True:
            job = self.jobs.get()
            self.busy = True
            try:
                res = self.agent.handle(job.utterance)
            except Exception as e:  # keep serving after a bug
                traceback.print_exc()
                res = AgentRunResult(utterance=job.utterance, source="error", error=str(e), message=f"Internal error: {e}")
            finally:
                self.busy = False
            job.result = res
            self._log(res)
            if res.llm_calls:
                self._warm()
            problem = bool(res.error) or any((not r.ok) and r.blocked_reason != "declined by user" for r in res.results)
            if job.done is None:
                self.notify(res.message, problem=problem)
            else:
                job.done.set()
            print(f"[{time.strftime('%H:%M:%S')}] {res.source:<12} {job.utterance!r} -> {res.message}  ({res.latency_ms:.0f} ms)", flush=True)

    def _log(self, res: AgentRunResult) -> None:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": res.source,
                 "tools": [c.tool for c in res.action_calls], "ok": [r.ok for r in res.results],
                 "error": res.error, "latency_ms": round(res.latency_ms)}
        if self.cfg.get("log_transcripts"):
            entry["utterance"] = res.utterance
            entry["calls"] = [{"tool": c.tool, "args": c.args} for c in res.calls]
            entry["message"] = res.message
        try:
            with self.log_path.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            pass


class SettingsAPI:
    """Backs the /settings page: model picker, status, and a dry-run tester."""

    def __init__(self, service: AgentService):
        from .catalog import Downloads

        self.service = service
        self.downloads = Downloads()
        self._tester = None

    def state(self) -> Dict[str, Any]:
        from . import catalog, doctor, handy

        cfg = self.service.cfg
        try:
            models = catalog.listing(cfg)
            ollama = True
        except Exception:
            models, ollama = [], False
        checks = [{"status": st, "name": n, "detail": d, "fix": f} for st, n, d, f in doctor.run_checks(cfg)]
        return {
            "ram_gb": doctor.ram_gb(), "ollama": ollama, "models": models, "downloads": self.downloads.state,
            "brain": {"model": cfg["llm"]["model"], "base_url": cfg["llm"]["base_url"], "cloud": self.service.dest},
            "hotkeys": {"command": handy.command_hotkey(), "dictation": handy.dictation_hotkey()},
            "checks": checks, "dry_run": bool(cfg.get("dry_run")),
        }

    def _switch(self, tag: str) -> None:
        from . import catalog
        from . import llm as llm_mod

        cfg = self.service.cfg
        old = cfg["llm"]["model"] if not self.service.dest else None
        catalog.activate(cfg, tag)
        self.service.dest = config_mod.llm_destination(cfg)
        self.service.agent.llm = llm_mod.from_config(cfg)
        self._tester = None
        if old and old != tag:
            llm_mod.ollama_keep_alive(dict(cfg, llm=dict(cfg["llm"], model=old)), "0")  # free its memory
        self.service._warm()

    def memory(self):
        from .memory import MemoryStore

        mem = getattr(self.service.agent.runner.hands, "memory", None)
        return mem if mem is not None else MemoryStore(cfg=self.service.cfg)

    def memory_state(self) -> Dict[str, Any]:
        from .memory import MemoryFileError

        mem = self.memory()
        try:
            return {"enabled": mem.enabled, "entries": mem.list()}
        except MemoryFileError as e:
            return {"enabled": mem.enabled, "entries": [], "error": str(e)}

    def memory_post(self, path: str, body: Dict[str, Any]):
        from .memory import SOURCE_SETTINGS, MemoryFileError, MemoryRefused

        mem = self.memory()
        try:
            if path == "/api/memory/forget":
                eid = str(body.get("id") or "").strip()
                if not eid:
                    return 400, {"error": "id required"}
                return (200, {"ok": True}) if mem.forget_id(eid) else (404, {"error": "no such entry"})
            if path == "/api/memory/add":
                e = mem.remember(body.get("subject") or "me", body.get("key") or "", body.get("value") or "",
                                 source=SOURCE_SETTINGS)
                return 200, {"ok": True, "entry": e}
            if path == "/api/memory/enabled":
                if not isinstance(body.get("enabled"), bool):
                    return 400, {"error": "enabled must be true or false"}
                for cfg in (self.service.cfg, mem.cfg):  # the store may hold its own dict (dry runs)
                    cfg.setdefault("memory", {})["enabled"] = body["enabled"]
                config_mod.save(self.service.cfg)
                return 200, {"ok": True, "enabled": body["enabled"]}
        except MemoryRefused as e:
            return 400, {"error": str(e)}
        except MemoryFileError as e:
            return 500, {"error": str(e)}
        return 404, {"error": "not found"}

    def post(self, path: str, body: Dict[str, Any]):
        from . import catalog

        if path.startswith("/api/memory/"):
            return self.memory_post(path, body)

        tag = str(body.get("tag") or "").strip()
        if path == "/api/models/use":
            if not tag:
                return 400, {"error": "tag required"}
            if catalog.is_installed(tag):
                self._switch(tag)
                return 200, {"ok": True, "active": tag}
            self.downloads.start(tag, on_done=self._switch)
            return 202, {"ok": True, "downloading": tag}
        if path == "/api/models/remove":
            if tag == self.service.cfg["llm"]["model"]:
                return 409, {"error": "That model is active. Switch first."}
            try:
                catalog.remove(tag)
            except Exception as e:
                return 500, {"error": str(e)}
            return 200, {"ok": True}
        if path == "/api/try":
            text = str(body.get("utterance") or "").strip()[:300]
            if not text:
                return 400, {"error": "utterance required"}
            from .runtime import build

            if self._tester is None:
                self._tester = build(self.service.cfg, dry_run=True)
            return 200, self._tester.handle(text).to_dict()
        return 404, {"error": "not found"}


def make_handler(service: AgentService, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    own_origins = {f"http://{h}" for h in allowed_hosts}
    settings = SettingsAPI(service)

    class Handler(BaseHTTPRequestHandler):
        server_version = "voice-agent"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet default access log
            pass

        def _send(self, code: int, body: Any, ctype: str = "application/json") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _allowed(self, require_json: bool) -> bool:
            origin = self.headers.get("Origin")
            if origin and not (origin in own_origins and self.path.startswith("/api/")):
                self._send(403, {"error": "browser requests are not allowed"})
                return False
            if self.headers.get("Host", "") not in allowed_hosts:
                self._send(403, {"error": "bad host"})
                return False
            if require_json and "application/json" not in (self.headers.get("Content-Type") or ""):
                self._send(415, {"error": "content type must be application/json"})
                return False
            return True

        def _body(self) -> Optional[Dict[str, Any]]:
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    self._send(413, {"error": "too large"})
                    return None
                return json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, OSError):
                self._send(400, {"error": "invalid JSON"})
                return None

        def do_GET(self) -> None:
            if not self._allowed(require_json=False):
                return
            path = self.path.split("?")[0].rstrip("/")
            if path in ("/v1/models", "/models"):
                self._send(200, {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "local"}]})
            elif path == "/settings":
                page = (Path(__file__).parent / "web" / "settings.html").read_bytes()
                self._send(200, page, "text/html; charset=utf-8")
            elif path == "/api/state":
                self._send(200, settings.state())
            elif path == "/api/memory":
                self._send(200, settings.memory_state())
            elif path in ("/health", ""):
                self._send(200, {"ok": True, "dry_run": bool(service.cfg.get("dry_run")), "busy": service.busy,
                                 "queued": service.jobs.qsize(), "llm": service.cfg["llm"]["base_url"],
                                 "model": service.cfg["llm"]["model"], "cloud": service.dest})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._allowed(require_json=True):
                return
            path = self.path.split("?")[0].rstrip("/")
            body = self._body()
            if body is None:
                return
            if path in ("/v1/chat/completions", "/chat/completions"):
                utterance = extract_utterance(body)
                if utterance:
                    service.submit(utterance)
                if body.get("stream"):
                    chunk = {"id": "chatcmpl-x", "object": "chat.completion.chunk", "created": int(time.time()), "model": MODEL_ID,
                             "choices": [{"index": 0, "delta": {"role": "assistant", "content": HANDY_MARKER}, "finish_reason": "stop"}]}
                    data = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
                    self._send(200, data, "text/event-stream")
                else:
                    self._send(200, completion(HANDY_MARKER, body.get("model") or MODEL_ID))
            elif path.startswith("/api/"):
                code, out = settings.post(path, body)
                self._send(code, out)
            elif path == "/run":
                utterance = str(body.get("utterance") or "").strip()
                if not utterance:
                    self._send(400, {"error": "utterance required"})
                    return
                job = service.submit(utterance, wait=True)
                if job is None or job.done is None:
                    self._send(503, {"error": "busy"})
                    return
                job.done.wait(timeout=600)
                self._send(200, job.result.to_dict() if job.result else {"error": "timed out"})
            else:
                self._send(404, {"error": "not found"})

    return Handler


def serve(cfg: Dict[str, Any], agent: Any, notify: bool = True) -> None:
    host = cfg["server"]["host"]
    port = int(cfg["server"]["port"])
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Refusing to listen on a non-loopback address.")
    service = AgentService(cfg, agent, notify=notify)
    try:
        httpd = ThreadingHTTPServer((host, port), make_handler(service, port))
    except OSError as e:
        raise SystemExit(f"Can't listen on {host}:{port} ({e.strerror}). Is another `va serve` already running? Check: lsof -i :{port}")
    httpd.daemon_threads = True
    print(f"Voice Agent listening on http://{host}:{port}/v1  (model: {cfg['llm']['model']} at {cfg['llm']['base_url']}"
          + (", DRY RUN" if cfg.get("dry_run") else "") + ")", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
