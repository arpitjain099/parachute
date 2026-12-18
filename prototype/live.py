"""Live state shared between the agent worker and the Mac app's windows.

The app polls GET /api/ui to draw the listening pill and the confirmation
card, and answers prompts with POST /api/ui/answer. When no app window has
polled recently (plain `./va serve` in a terminal), confirmations fall back to
the AppleScript dialogs in ui.py, so the command line keeps working.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from .agent_types import AgentRunResult, ToolCall
from .tools import Asker, Confirmer

RESULT_HOLD_S = 4.0          # done / error / cancelled stay visible at least this long
READ_WORDS_PER_S = 3.0       # longer results stay up long enough to read
RESULT_HOLD_MAX_S = 15.0
CLIENT_FRESH_S = 3.0         # an app window polled within this long counts as present
MAX_ACTIVITY = 30
MAX_ITEMS = 50

CONFIRM_TITLES = {
    "trash_files": ("Move {n} to Trash?", "Move to Trash"),
    "move_files": ("Move {n}?", "Move"),
    "quit_app": ("Quit {name}?", "Quit"),
    "create_reminder": ("Create this reminder?", "Create reminder"),
    "create_event": ("Add this to your calendar?", "Add event"),
    "forget": ("Forget this?", "Forget"),
    "undo_last": ("Undo the last change?", "Undo"),
    "gmail_compose": ("Attach {n} to a draft?", "Open draft"),
}
CANCEL_BY_DEFAULT = {"move_files", "trash_files", "forget"}
FIELD_LABELS = {"paths": "Files", "destination": "Move to", "name": "App", "title": "Reminder",
                "due": "When", "list": "List", "attachments": "Files", "to": "To"}
EDITABLE = {
    "quit_app": ["name"],
    "move_files": ["destination", "paths"],
    "trash_files": ["paths"],
    "create_reminder": ["title", "due", "list"],
    "create_event": ["title", "start", "end", "calendar"],
    "gmail_compose": ["to", "attachments"],
}

KIND_BY_TOOL = {
    "move_files": "files", "trash_files": "files", "search_files": "files", "list_folder": "files", "finder_selection": "files", "list_windows": "app",
    "open_file": "files", "undo_last": "files",
    "remember": "memory", "recall": "memory", "forget": "memory",
    "gmail_search": "mail", "gmail_compose": "mail",
    "create_reminder": "reminder", "list_reminders": "reminder", "create_event": "calendar", "list_events": "calendar",
    "open_app": "app", "quit_app": "app", "set_volume": "app", "media_control": "app",
    "open_url": "search", "web_search": "search", "lookup_contact": "other",
}
UNDOABLE = {"move_files", "trash_files"}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def hold_for(message: str) -> float:
    """Seconds a result stays on screen: 4 s, more for long ones, at most 15 s."""
    return min(RESULT_HOLD_MAX_S, max(RESULT_HOLD_S, len((message or "").split()) / READ_WORDS_PER_S))


class LiveState:
    def __init__(self):
        self._lock = threading.Lock()
        self.seq = 0
        self.phase = "idle"
        self.utterance = ""
        self.message = ""
        self.cloud = ""
        self.paused = False
        self.prompt: Optional[Dict[str, Any]] = None
        self._answer: Optional[Dict[str, Any]] = None
        self._answered = threading.Event()
        self._phase_at = 0.0
        self._last_poll = 0.0
        self.activity: List[Dict[str, Any]] = []
        self.memory_lookup: Optional[Callable[[str, str], Optional[str]]] = None

    # ------------------------------------------------------------ snapshot

    def snapshot(self, poll: bool = True) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            if poll:
                self._last_poll = now
            if self.phase in ("done", "error", "cancelled") and now - self._phase_at > hold_for(self.message):
                self.phase = "idle"
                self.seq += 1
            if self.prompt and now > self.prompt["expires_at"]:
                self._resolve_locked({"answer": "cancel", "timeout": True})
            return {"seq": self.seq, "phase": self.phase, "utterance": self.utterance, "message": self.message,
                    "cloud": self.cloud, "paused": self.paused, "prompt": self.prompt}

    def app_present(self) -> bool:
        return time.time() - self._last_poll < CLIENT_FRESH_S

    def _set(self, **kw: Any) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)
            if "phase" in kw:
                self._phase_at = time.time()
            self.seq += 1

    # ------------------------------------------------------------ job lifecycle

    def started(self, utterance: str, cloud: str = "") -> None:
        self._set(phase="working", utterance=utterance, message="", cloud=cloud or "")

    def finished(self, res: AgentRunResult, problem: bool) -> None:
        declined = res.message == "Cancelled." or any(r.blocked_reason == "declined by user" for r in res.results)
        phase = "cancelled" if declined else ("error" if problem else "done")
        self._set(phase=phase, message=res.message or "")
        if res.action_calls or res.error or res.message:
            self._add_activity(res, phase)

    def set_paused(self, paused: bool) -> None:
        self._set(paused=bool(paused))

    # ------------------------------------------------------------ activity

    def _add_activity(self, res: AgentRunResult, phase: str) -> None:
        tools = [c.tool for c in res.action_calls]
        kind = "error" if phase == "error" else next((KIND_BY_TOOL[t] for t in tools if t in KIND_BY_TOOL), "other")
        undoable = phase == "done" and any(r.ok and r.executed and r.tool in UNDOABLE for r in res.results)
        memory_id = None
        for r in res.results:
            if (r.tool == "remember" and r.ok and str(r.output or "").startswith("Remembered")
                    and self.memory_lookup is not None):
                try:
                    memory_id = self.memory_lookup(str(r.args.get("subject") or "me"), str(r.args.get("key") or ""))
                except Exception:
                    memory_id = None
        item = {"id": "a_" + uuid.uuid4().hex[:8], "ts": time.time(), "title": res.message or "Done",
                "detail": res.utterance, "kind": kind, "undo": False, "undoable": undoable, "memory_id": memory_id}
        with self._lock:
            self.activity.insert(0, item)
            del self.activity[MAX_ACTIVITY:]
            self.seq += 1

    def activity_list(self) -> List[Dict[str, Any]]:
        with self._lock:
            out = []
            newest_undo = next((a["id"] for a in self.activity if a.get("undoable")), None)
            for a in self.activity:
                d = {k: v for k, v in a.items() if k != "undoable"}
                d["undo"] = a["id"] == newest_undo
                out.append(d)
            return out

    def mark_undone(self) -> None:
        with self._lock:
            for a in self.activity:
                if a.get("undoable"):
                    a["undoable"] = False
                    break
            self.seq += 1

    # ------------------------------------------------------------ prompts

    def ask(self, prompt: Dict[str, Any], timeout_s: float) -> Dict[str, Any]:
        """Publish a prompt and block until it is answered or expires."""
        pid = "p_" + uuid.uuid4().hex[:8]
        prompt = dict(prompt, id=pid, expires_at=time.time() + timeout_s)
        with self._lock:
            self.prompt = prompt
            self._answer = None
            self._answered.clear()
            self.seq += 1
        self._answered.wait(timeout_s + 1)
        with self._lock:
            ans = self._answer or {"answer": "cancel", "timeout": True}
            if self.prompt and self.prompt.get("id") == pid:
                self.prompt = None
                self.seq += 1
            return ans

    def answer(self, body: Dict[str, Any]) -> bool:
        with self._lock:
            if not self.prompt or body.get("id") != self.prompt.get("id"):
                return False
            self._resolve_locked(body)
            return True

    def cancel_prompt(self) -> None:
        """Close an open confirmation as cancelled (a newer command replaced it)."""
        with self._lock:
            if self.prompt:
                self._resolve_locked({"id": self.prompt.get("id"), "answer": "cancel"})

    def _resolve_locked(self, body: Dict[str, Any]) -> None:
        self._answer = dict(body)
        self.prompt = None
        self.seq += 1
        self._answered.set()


def confirm_prompt(call: ToolCall, summary: str) -> Dict[str, Any]:
    args = call.args
    paths = next((v for v in (args.get("paths"), args.get("attachments")) if isinstance(v, list)), [])
    title_t, label = CONFIRM_TITLES.get(call.tool, ("Go ahead?", "Confirm"))
    title = title_t.format(n=_plural(len(paths), "file"), name=args.get("name") or "this app")
    fields = []
    for f in EDITABLE.get(call.tool, []):
        v = args.get(f, "")
        fields.append({"name": f, "label": FIELD_LABELS.get(f, f.capitalize()),
                       "value": list(v) if isinstance(v, list) else str(v or ""), "multiline": isinstance(v, list)})
    return {"kind": "confirm", "tool": call.tool, "title": title, "summary": summary, "confirm_label": label,
            "default": "cancel" if call.tool in CANCEL_BY_DEFAULT else "confirm",
            "items": [str(p) for p in paths[:MAX_ITEMS]], "fields": fields}


def _clean_field(name: str, value: Any, original: Any) -> Any:
    if isinstance(original, list):
        if isinstance(value, str):
            value = value.splitlines()
        if not isinstance(value, list):
            return original
        return [str(v).strip() for v in value if str(v).strip()]
    return str(value).strip() if value is not None else original


class WebConfirmer(Confirmer):
    """Shows the confirmation card in the app; falls back to a dialog when no
    app window is open."""

    def __init__(self, live: LiveState, fallback: Confirmer, timeout_s: int = 90):
        self.live = live
        self.fallback = fallback
        self.timeout_s = timeout_s

    def confirm(self, call: ToolCall, summary: str) -> Optional[Dict[str, Any]]:
        if not self.live.app_present():
            return self.fallback.confirm(call, summary)
        ans = self.live.ask(confirm_prompt(call, summary), self.timeout_s)
        if ans.get("answer") != "confirm":
            return None
        args = dict(call.args)
        edits = ans.get("fields") if isinstance(ans.get("fields"), dict) else {}
        for f in EDITABLE.get(call.tool, []):
            if f in edits:
                args[f] = _clean_field(f, edits[f], call.args.get(f))
        return args


class WebAsker(Asker):
    def __init__(self, live: LiveState, fallback: Asker, timeout_s: int = 90):
        self.live = live
        self.fallback = fallback
        self.timeout_s = timeout_s

    def choose(self, prompt: str, options: List[str]) -> Optional[str]:
        if not options:
            return None
        if len(options) == 1:
            return options[0]
        if not self.live.app_present():
            return self.fallback.choose(prompt, options)
        ans = self.live.ask({"kind": "choose", "title": prompt, "options": options[:20]}, self.timeout_s)
        choice = ans.get("choice")
        return choice if choice in options else None
