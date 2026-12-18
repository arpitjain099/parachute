"""Native macOS confirmation card and chooser (SPEC: confirmations).

Phase 0 uses AppleScript dialogs: a card that names the action, with
Cancel / Edit / Confirm. Edit opens one field at a time; the edited values are
what run. No answer within the timeout counts as Cancel.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import osa
from .agent_types import ToolCall
from .tools import Asker, Confirmer

# Fields the user may change before a high-risk call runs.
EDITABLE = {
    "quit_app": ["name"],
    "move_files": ["destination", "paths"],
    "trash_files": ["paths"],
    "create_reminder": ["title", "due", "list"],
    "create_event": ["title", "start", "end", "calendar"],
}
# Return confirms, as the spec says, except where an accidental Return (typed
# into another app as the card appears) could move or trash files.
CANCEL_BY_DEFAULT = {"move_files", "trash_files"}
LABELS = {"paths": "Files (one per line)", "due": "Due (e.g. tomorrow 5pm, or empty)"}


class DialogConfirmer(Confirmer):
    def __init__(self, timeout_s: int = 90, badge: str = ""):
        self.timeout_s = timeout_s
        self.badge = badge

    def confirm(self, call: ToolCall, summary: str) -> Optional[Dict[str, Any]]:
        args = dict(call.args)
        fields = EDITABLE.get(call.tool, [])
        title = "Voice Agent: confirm" + (f" ({self.badge})" if self.badge else "")
        while True:
            try:
                default = "Cancel" if call.tool in CANCEL_BY_DEFAULT else "Confirm"
                choice = osa.run("confirm", [title, summary, str(self.timeout_s), "1" if fields else "0", default],
                                 timeout=self.timeout_s + 10)
            except osa.OsaError as e:
                osa.notify(f"Couldn't show the confirmation, so nothing ran: {e}")
                return None
            if choice != "edit":
                return args if choice == "run" else None
            for f in fields:
                cur = args.get(f, "")
                cur_text = "\n".join(cur) if isinstance(cur, list) else str(cur or "")
                try:
                    out = osa.run("edit_field", [title, LABELS.get(f, f.capitalize()), cur_text, str(self.timeout_s)],
                                  timeout=self.timeout_s + 10)
                except osa.OsaError:
                    return None
                if not out.startswith("ok"):
                    return None
                value = out[3:] if len(out) > 2 else ""
                args[f] = [v.strip() for v in value.replace("\r", "\n").split("\n") if v.strip()] if isinstance(cur, list) else value.strip()
            from .tools import describe

            summary = describe(ToolCall(call.tool, args))


class DialogAsker(Asker):
    def __init__(self, timeout_s: int = 90):
        self.timeout_s = timeout_s

    def choose(self, prompt: str, options: List[str]) -> Optional[str]:
        if not options:
            return None
        if len(options) == 1:
            return options[0]
        try:
            out = osa.run("choose", ["Voice Agent", prompt] + options[:20], timeout=self.timeout_s + 10)
        except osa.OsaError:
            return None
        return out if out in options else None
