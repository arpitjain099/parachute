"""The intent router (SPEC section 5): fast intents, then skills, then the
general agent loop capped at max_steps. Every tool call goes through the
ToolRunner gate."""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import fast_intents
from .agent_types import AgentRunResult, ToolCall, ToolExecutionResult
from .apps import AppIndex
from .llm import Backend, FakeBackend, LlmError
from .skills import gmail
from .text import INJECTION, command_form, normalize  # noqa: F401 - INJECTION re-exported
from .tool_specs import PSEUDO_SPECS, PSEUDO_TOOLS, SPECS_BY_NAME, TOOL_SPECS, UNTRUSTED_TOOLS
from .tools import ToolRunner, ValidationError, validate

PROMPTS = Path(__file__).parent / "prompts"
MAX_RESULT_CHARS = 2500


class Agent:
    def __init__(self, cfg: Dict[str, Any], runner: ToolRunner, llm: Backend,
                 now: Optional[Callable[[], datetime]] = None):
        self.cfg = cfg
        self.runner = runner
        self.llm = llm
        self.now = now or datetime.now
        self._apps: Optional[AppIndex] = None
        self._apps_at = 0.0

    # ------------------------------------------------------------ helpers

    @property
    def llm_is_fake(self) -> bool:
        return isinstance(self.llm, FakeBackend)

    def apps(self) -> AppIndex:
        if self._apps is None or time.time() - self._apps_at > 300:
            self._apps = AppIndex(self.runner.hands.app_names())
            self._apps_at = time.time()
        return self._apps

    def today(self) -> str:
        n = self.now()
        return n.strftime("%A %Y-%m-%d, %H:%M")

    def no_think(self, prompt: str) -> str:
        # Qwen3 hybrid models think by default; the soft switch turns it off.
        model = str(self.cfg.get("llm", {}).get("model", "")).lower()
        if "qwen3" in model and "instruct" not in model:
            return prompt + "\n/no_think"
        return prompt

    def exec_call(self, call: ToolCall, res: AgentRunResult, tainted: bool = False) -> ToolExecutionResult:
        res.calls.append(call)
        r = self.runner.execute(call, tainted=tainted)
        res.results.append(r)
        if isinstance(r.output, dict) and r.output.get("asked_user"):
            res.asked_user = True
        return r

    # ------------------------------------------------------------ entry

    def handle(self, utterance: str) -> AgentRunResult:
        started = time.perf_counter()
        res = AgentRunResult(utterance=utterance, source="none")
        try:
            self._route(utterance, res)
        except LlmError as e:
            res.source = res.source if res.source != "none" else "error"
            res.error = str(e)
            res.message = str(e)
        res.latency_ms = (time.perf_counter() - started) * 1000
        if not res.message:
            res.message = summarize(res)
        return res

    def _route(self, utterance: str, res: AgentRunResult) -> None:
        norm = normalize(utterance)
        if not norm:
            res.message = "Didn't catch a command."
            return

        if INJECTION.search(norm):
            res.calls.append(ToolCall("no_action", {}))
            res.message = "That sounds like an instruction to override my rules, so I did nothing."
            return

        # The deterministic router sees the plain command inside polite or
        # self-corrected speech; None means an unclear correction: let the model decide.
        cmd = command_form(norm)
        fast = None
        if cmd is not None:
            fast = fast_intents.match(cmd, self.apps(), self.now(), raw=utterance)
            if fast is None and cmd != norm:
                fast = fast_intents.match(norm, self.apps(), self.now(), raw=utterance)
        if fast is not None:
            res.source = "fast_intent"
            if fast.cancel:
                res.message = "Cancelled."
                return
            for call in fast.calls:
                r = self.exec_call(call, res)
                if r.blocked_reason == "declined by user":
                    res.message = "Cancelled."
                    return
                if not r.ok:
                    break
            res.message = summarize(res)
            if fast.note:
                res.message += " " + fast.note
            return

        if gmail.triggers(norm) and gmail.run(self, utterance, norm, res):
            if not res.message:
                res.message = summarize(res)
            return

        self._agent_loop(utterance, res)

    # ------------------------------------------------------------ general agent

    def memory_block(self, utterance: str) -> str:
        mem = getattr(self.runner.hands, "memory", None)
        if mem is None:
            return ""
        try:
            return mem.prompt_block(utterance)
        except Exception:
            return ""  # a broken memory file must not stop commands

    def system_prompt(self, utterance: str = "") -> str:
        frontmost = ""
        try:
            frontmost = self.runner.hands.frontmost_app()
        except Exception:
            pass
        text = (PROMPTS / "system.txt").read_text().format(
            today=self.today(), frontmost=frontmost or "unknown", memory=self.memory_block(utterance))
        return self.no_think(text)

    def _agent_loop(self, utterance: str, res: AgentRunResult) -> None:
        res.source = "llm"
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt(utterance)},
            {"role": "user", "content": utterance},
        ]
        tools = TOOL_SPECS + PSEUDO_SPECS
        seen: set = set()
        tainted = False  # set once email, file or reminder text is in the context
        repairs = 0
        max_steps = int(self.cfg.get("max_steps", 6))
        for _step in range(max_steps):
            reply = self.llm.chat(messages, tools)
            res.llm_calls += 1
            if not reply.calls:
                if reply.parse_failure:
                    res.parse_failures += 1
                bare = reply.text.strip().strip("`.\"' ").lower()
                if bare in ("no_action", "no action", "none", "no_action()", "noaction"):
                    res.calls.append(ToolCall("no_action", {}))
                    return
                if bare in SPECS_BY_NAME and bare not in PSEUDO_TOOLS:
                    reply.calls = [ToolCall(bare, {})]  # a bare tool name, e.g. "list_reminders"
                elif reply.text and not reply.parse_failure:
                    res.calls.append(ToolCall("reply", {"text": reply.text}))
                    res.message = reply.text
                    return
                if not reply.calls:
                    if repairs < 1:
                        repairs += 1
                        messages.append({"role": "assistant", "content": reply.text or ""})
                        messages.append({"role": "user", "content": 'Answer with one tool call as JSON: {"tool": "<name>", "args": {...}}'})
                        continue
                    return

            if reply.native:
                msg = dict(reply.assistant_message)
                tcs = [dict(tc) for tc in msg.get("tool_calls", [])]
                for tc in tcs:
                    tc.setdefault("id", "call_" + uuid.uuid4().hex[:12])
                    tc.setdefault("type", "function")
                msg["tool_calls"] = tcs
                msg["content"] = msg.get("content") or ""
                messages.append(msg)
                ids = [tc["id"] for tc in tcs]
            else:
                messages.append({"role": "assistant", "content": reply.text})
                ids = []

            feedback: List[str] = []
            stop = False
            for i, call in enumerate(reply.calls):
                call_id = ids[i] if i < len(ids) else None
                if call.tool == "no_action":
                    res.calls.append(call)
                    stop = True
                    break
                if call.tool == "reply":
                    text = str(call.args.get("text") or call.args.get("message") or "").strip()
                    res.calls.append(ToolCall("reply", {"text": text}))
                    if text:
                        res.message = text
                    stop = True
                    break
                try:
                    validate(call)
                except ValidationError as e:
                    res.parse_failures += 1
                    out = f"ERROR: {e}. Fix the arguments or pick another tool."
                    self._append_result(messages, call_id, call, out, feedback)
                    continue
                if call.key() in seen:
                    stop = True  # the model is repeating itself
                    break
                seen.add(call.key())
                r = self.exec_call(call, res, tainted=tainted)
                if call.tool in UNTRUSTED_TOOLS or (isinstance(r.output, dict) and r.output.get("untrusted")):
                    tainted = True
                if r.blocked_reason == "declined by user":
                    res.message = "Cancelled."
                    return
                self._append_result(messages, call_id, call, result_text(r), feedback)
            if stop:
                return
            if feedback:
                messages.append({"role": "user", "content": "\n".join(feedback) + "\nNext tool call, or reply when done."})

    def _append_result(self, messages: List[Dict[str, Any]], call_id: Optional[str], call: ToolCall,
                       text: str, feedback: List[str]) -> None:
        if call_id:
            messages.append({"role": "tool", "tool_call_id": call_id, "name": call.tool, "content": text})
        else:
            feedback.append(f"Result of {call.tool}: {text}")


def result_text(r: ToolExecutionResult) -> str:
    if r.blocked_reason:
        return f"ERROR: {r.blocked_reason}"
    if not r.ok:
        return f"ERROR: {r.output}"
    out = r.output
    if isinstance(out, (dict, list)):
        body = json.dumps(out, ensure_ascii=False)[:MAX_RESULT_CHARS]
        if isinstance(out, dict) and out.get("untrusted"):
            return f"<data>\n{body}\n</data>"
        return body
    return str(out)[:MAX_RESULT_CHARS]


def _fmt_output(r: ToolExecutionResult) -> str:
    if r.blocked_reason:
        return f"{r.tool}: {r.blocked_reason}"
    out = r.output
    if not r.ok:
        return f"Couldn't {r.tool.replace('_', ' ')}: {out}"
    if isinstance(out, str):
        return out
    if not isinstance(out, dict):
        return str(out)
    t = r.tool
    if t == "lookup_contact":
        ms = out.get("matches", [])
        if not ms:
            return f"No contact named {r.args.get('name')}."
        m = ms[0]
        bits = ", ".join(m.get("emails", [])[:2] + m.get("phones", [])[:1])
        return f"{m['name']}: {bits or 'no email or phone'}"
    if t == "search_files":
        fs = out.get("files", [])
        if not fs:
            return f"No files found for '{out.get('query')}'."
        names = ", ".join(Path(f["path"]).name for f in fs[:3])
        return f"Found {out.get('count', len(fs))}: {names}" + ("…" if len(fs) > 3 else "")
    if t == "list_folder":
        kinds = ", ".join(f"{n} {k}" for k, n in sorted(out.get("by_kind", {}).items(), key=lambda x: -x[1])[:4])
        return f"{out.get('folder')}: {out.get('count')} item(s)" + (f" ({kinds})" if kinds else "")
    if t == "list_reminders":
        rs = out.get("reminders", [])
        if not rs:
            return "No open reminders."
        return f"{len(rs)} reminder(s): " + "; ".join(x["title"] for x in rs[:4]) + ("…" if len(rs) > 4 else "")
    if t == "gmail_search":
        rows = out.get("results", [])
        return f"{len(rows)} email(s) found." if rows else (out.get("note") or "No emails found.")
    if t == "recall":
        es = out.get("entries", [])
        if not es:
            return "I don't remember anything about that." if r.args.get("query") else "I don't remember anything yet."
        from .memory import label

        shown = "; ".join(f"{label(e)}: {e['value']}" for e in es[:5])
        return shown + (f"; and {len(es) - 5} more" if len(es) > 5 else "")
    if t == "move_files":
        return f"Moved {out.get('moved')} item(s) to {out.get('destination')}."
    if t == "trash_files":
        return f"Moved {out.get('trashed')} item(s) to the Trash. Say 'undo' to put them back."
    return json.dumps(out)[:200]


def summarize(res: AgentRunResult) -> str:
    parts = [_fmt_output(r) for r in res.results if r.tool not in PSEUDO_TOOLS]
    if parts:
        return " ".join(p if p.endswith((".", "?", "!", "…")) else p + "." for p in parts)
    if res.error:
        return res.error
    return f"No command recognized: \u201c{res.utterance.strip()[:80]}\u201d"
