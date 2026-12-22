"""Tool runner: schema validation, the risk gate, and dispatch to either the
real macOS hands or the dry-run fakes.

The gate is the one place a tool runs. A high-risk call reaches the hands only
after the Confirmer returns approved arguments; there is no flag that skips it.
The only auto-approving confirmer refuses to work with real hands.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .agent_types import ToolCall, ToolExecutionResult
from .tool_specs import PSEUDO_TOOLS, SPECS_BY_NAME, TAINT_BLOCKED, risk_of, risk_of_call  # noqa: F401


class ToolError(Exception):
    """A tool ran but failed in a way the user should hear about."""


class ValidationError(Exception):
    pass


FOLDER_ALIASES = {
    "downloads": "~/Downloads",
    "download": "~/Downloads",
    "documents": "~/Documents",
    "docs": "~/Documents",
    "desktop": "~/Desktop",
    "home": "~",
    "home folder": "~",
    "pictures": "~/Pictures",
    "photos folder": "~/Pictures",
    "music folder": "~/Music",
    "movies": "~/Movies",
    "videos": "~/Movies",
    "applications": "/Applications",
}


def expand_path(p: str, home: Optional[Path] = None) -> Path:
    home = home or Path.home()
    s = p.strip().strip("'\"")
    low = s.lower().rstrip("/\\")
    low = low[3:] if low.startswith("my ") else low
    low = low[:-7] if low.endswith(" folder") else low
    if low in FOLDER_ALIASES:
        s = FOLDER_ALIASES[low]
    if s in ("~", "~/", "~\\"):
        return home
    # The Windows file index hands the home prefix back with backslashes
    # (~\Downloads\x), so accept either separator and split on both. Only this
    # branch is touched: the absolute and relative fallbacks below keep their
    # original behavior (e.g. a rooted '/etc/hosts' stays drive-anchored on
    # Windows so the attachment guard still flags it).
    if s[:2] in ("~/", "~\\"):
        return home.joinpath(*re.split(r"[\\/]+", s[2:]))
    path = Path(s)
    if not path.is_absolute():
        # 'Downloads/foo.pdf' -> ~/Downloads/foo.pdf
        first = s.split("/", 1)[0].lower()
        if first in FOLDER_ALIASES:
            base = expand_path(first, home)
            rest = s.split("/", 1)[1] if "/" in s else ""
            return base / rest if rest else base
        return home / s
    return path


# ---------------------------------------------------------------- validation

MAX_ATTACHMENTS = 5
MAX_ATTACHMENT_MB = 20
_SECRET_NAME = re.compile(r"(?:^id_(?:rsa|dsa|ecdsa|ed25519)|\.(?:pem|key|p12|pfx|keychain(?:-db)?|kdbx|ovpn|asc|gpg)$|"
                          r"^\.?env(?:\..*)?$|credential|secret|password|passwd|token|wallet|seed phrase)", re.I)
_PRIVATE_DIRS = {"Library", ".ssh", ".gnupg", ".aws", ".config", ".kube", ".docker", ".password-store", "Keychains"}


def _when(iso: str) -> str:
    """'2026-12-18T15:00' -> 'Fri Dec 18, 3:00 PM'; anything else as given."""
    from datetime import datetime
    try:
        d = datetime.fromisoformat(str(iso))
    except ValueError:
        return str(iso)
    return d.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")


def attachment_problem(path: str) -> Optional[str]:
    """Why a file must not leave the Mac as an attachment, or None. Pure policy on
    the path; the hands also check the file itself (exists, size, symlinks)."""
    p = expand_path(path)
    home = expand_path("~")
    try:
        rel = p.relative_to(home)
    except ValueError:
        return f"{path} is outside your home folder"
    if not rel.parts:
        return "that is your whole home folder"
    for part in rel.parts:
        if part in _PRIVATE_DIRS or part.startswith("."):
            return f"{p.name} is in a private or hidden folder"
    if _SECRET_NAME.search(p.name):
        return f"{p.name} looks like a key, password or credentials file"
    return None


def validate(call: ToolCall) -> ToolCall:
    """Check args against the tool's schema, coercing the small mistakes small
    models make (numbers as strings, one path instead of a list)."""
    spec = SPECS_BY_NAME.get(call.tool)
    if spec is None:
        raise ValidationError(f"unknown tool '{call.tool}'")
    schema = spec["schema"]
    props: Dict[str, Any] = schema.get("properties", {})
    args = dict(call.args or {})
    for k in list(args):
        if k not in props:
            del args[k]  # ignore invented keys rather than fail
    for k, ps in props.items():
        if k not in args or args[k] is None:
            args.pop(k, None)
            continue
        v = args[k]
        t = ps.get("type")
        if t == "integer":
            if isinstance(v, str):
                from .text import words_to_number

                n = words_to_number(v)
                if n is None:
                    raise ValidationError(f"{k} must be a number")
                v = n
            if isinstance(v, float):
                v = int(round(v))
            if not isinstance(v, int) or isinstance(v, bool):
                raise ValidationError(f"{k} must be a number")
            if "minimum" in ps:
                v = max(ps["minimum"], v)
            if "maximum" in ps:
                v = min(ps["maximum"], v)
        elif t == "string":
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                v = str(v)
            if not isinstance(v, str):
                raise ValidationError(f"{k} must be text")
            v = v.strip()
            if "enum" in ps:
                low = v.lower()
                if low not in ps["enum"]:
                    raise ValidationError(f"{k} must be one of {', '.join(ps['enum'])}")
                v = low
        elif t == "array":
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ValidationError(f"{k} must be a list of text")
            v = [x.strip() for x in v if x.strip()]
            if len(v) < ps.get("minItems", 0):
                raise ValidationError(f"{k} needs at least {ps['minItems']} item")
        args[k] = v
    for k in schema.get("required", []):
        if k not in args or args[k] in ("", []):
            # gmail_compose may open with an empty recipient; the user fills it in.
            if not (call.tool == "gmail_compose" and k == "to" and k in args):
                raise ValidationError(f"missing {k}")
    if call.tool == "gmail_compose" and args.get("attachments"):
        if len(args["attachments"]) > MAX_ATTACHMENTS:
            raise ValidationError(f"at most {MAX_ATTACHMENTS} attachments")
        for a in args["attachments"]:
            why = attachment_problem(a)
            if why:
                raise ValidationError(f"I won't attach that: {why}")
    if call.tool == "set_volume" and "level" not in args and "change" not in args:
        raise ValidationError("give level or change")
    if call.tool == "remember":
        if len(args.get("subject", "")) > 60 or len(args["key"]) > 40 or len(args["value"]) > 500:
            raise ValidationError("subject, key or value is too long")
    if call.tool in ("recall", "forget") and len(args.get("query", "")) > 200:
        raise ValidationError("query is too long")
    return ToolCall(call.tool, args)


# ---------------------------------------------------------------- confirmation

class Confirmer:
    """Decides on high-risk calls. Returns the (possibly edited) args to run,
    or None when the user declines."""

    allows_real_hands = True

    def confirm(self, call: ToolCall, summary: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError


class AutoApproveConfirmer(Confirmer):
    """Dry-run only: approves everything and records what it saw."""

    allows_real_hands = False

    def __init__(self, approve: bool = True):
        self.approve = approve
        self.seen: List[ToolCall] = []

    def confirm(self, call: ToolCall, summary: str) -> Optional[Dict[str, Any]]:
        self.seen.append(call)
        return dict(call.args) if self.approve else None


class Asker:
    """Asks the user to pick one option (ambiguous contacts and the like)."""

    def choose(self, prompt: str, options: List[str]) -> Optional[str]:
        raise NotImplementedError


class FirstOptionAsker(Asker):
    def __init__(self):
        self.asked: List[Tuple[str, List[str]]] = []

    def choose(self, prompt: str, options: List[str]) -> Optional[str]:
        self.asked.append((prompt, options))
        return options[0] if options else None


# ---------------------------------------------------------------- runner

def describe(call: ToolCall, preview: Optional[List[str]] = None) -> str:
    """One-line human summary for confirmations and notifications."""
    a = call.args
    t = call.tool
    if t == "forget":
        lines = preview or []
        head = "\n".join("\u2022 " + x for x in lines[:8])
        more = f"\n...and {len(lines) - 8} more" if len(lines) > 8 else ""
        what = "EVERYTHING I remember" if str(a.get("query", "")).lower() in ("everything", "all", "*") else f"memory matching '{a.get('query')}'"
        if not lines:
            return f"Forget {what}. (Nothing matches right now.)"
        return f"Forget {what} ({len(lines)} item(s)):\n{head}{more}"
    if t == "quit_app":
        return f"Quit {a.get('name')}"
    if t == "move_files":
        paths = a.get("paths", [])
        head = "\n".join("• " + Path(p).name for p in paths[:8])
        more = f"\n…and {len(paths) - 8} more" if len(paths) > 8 else ""
        return f"Move {len(paths)} item(s) to {a.get('destination')}:\n{head}{more}"
    if t == "trash_files":
        paths = a.get("paths", [])
        head = "\n".join("• " + str(p) for p in paths[:8])
        more = f"\n…and {len(paths) - 8} more" if len(paths) > 8 else ""
        return f"Move {len(paths)} item(s) to the Trash:\n{head}{more}"
    if t == "create_reminder":
        due = f"\nDue: {a['due']}" if a.get("due") else ""
        lst = f"\nList: {a['list']}" if a.get("list") else ""
        return f"Add reminder: {a.get('title')}{due}{lst}"
    if t == "create_event":
        when = "all day " + str(a.get("start", ""))[:10] if a.get("all_day") else _when(a.get("start", ""))
        end = ""
        if a.get("end") and not a.get("all_day"):
            same_day = str(a["end"])[:10] == str(a.get("start", ""))[:10]
            end = " to " + (_when(a["end"]).split(", ")[-1] if same_day else _when(a["end"]))
        cal = f"\nCalendar: {a['calendar']}" if a.get("calendar") else ""
        return f"Add event: {a.get('title')}\nWhen: {when}{end}{cal}"
    if t == "undo_last":
        return "Undo the last file action"
    if t == "gmail_compose" and a.get("attachments"):
        files = a["attachments"]
        head = "\n".join("\u2022 " + str(p) for p in files[:MAX_ATTACHMENTS])
        return (f"Open a draft to {a.get('to') or '(no recipient)'} with {len(files)} attachment(s):\n{head}\n"
                f"You still press Send.")
    parts = ", ".join(f"{k}={v}" for k, v in a.items())
    return f"{t}({parts})"


PROTECTED_FOLDERS = ("~/Documents", "~/Desktop", "~/Downloads", "~/Pictures", "~/Movies", "~/Music")


class ToolRunner:
    def __init__(self, hands: Any, confirmer: Confirmer, asker: Asker, dry_run: bool, show_only: bool = False):
        if not dry_run and not confirmer.allows_real_hands:
            raise RuntimeError("auto-approving confirmer can only be used in dry-run mode")
        self.hands = hands
        self.confirmer = confirmer
        self.asker = asker
        self.dry_run = dry_run
        # "Show me" mode: read the real screen, but describe any action instead of doing it.
        self.show_only = show_only

    def _bulk_guard(self, paths: List[str]) -> None:
        """Refuse to empty a whole top-level folder in one go, however the
        request was phrased ("trash everything in downloads"). Name a type
        or specific files instead. Two files count: a nearly empty Desktop is still
        the whole Desktop."""
        if len(paths) < 2:
            return
        home = expand_path("~")
        by_parent: Dict[str, int] = {}
        for p in paths:
            parent = expand_path(p).parent
            by_parent[str(parent)] = by_parent.get(str(parent), 0) + 1
        for folder in PROTECTED_FOLDERS:
            full = str(expand_path(folder))
            n = by_parent.get(full, 0)
            if n < 2:
                continue
            try:
                total = int(self.hands.list_folder(path=folder).get("count", 0))
            except Exception:
                continue
            if total and n >= total:
                label = folder.replace("~/", "")
                raise ValidationError(f"that would empty your whole {label} folder. Name the files or a type, "
                                      f"like 'old installers in {label.lower()}'")
        del home

    def execute(self, call: ToolCall, tainted: bool = False) -> ToolExecutionResult:
        """tainted: untrusted content (email, files, reminders) has already entered
        this request's context, so tools that change memory are refused."""
        started = time.perf_counter()
        risk = risk_of_call(call.tool, call.args or {})
        ui = getattr(self.hands, "ui_bridge", None) is not None and call.tool in getattr(self.hands, "ui_tools", ())
        if ui:  # app control: risk depends on what the element is
            risk = self.hands.ui_risk(call.tool, call.args or {})
        res = ToolExecutionResult(tool=call.tool, args=dict(call.args), risk=risk, executed=False, dry_run=self.dry_run)
        if call.tool in PSEUDO_TOOLS:
            res.ok = True
            return res
        try:
            if tainted and call.tool in TAINT_BLOCKED:
                res.ok = False
                res.blocked_reason = ("memory can't be changed in a request that has read email, files or reminders. "
                                      "The user must ask for it directly")
                return res
            call = validate(call)
            res.args = dict(call.args)
            if self.show_only and risk != "read":
                # "Show me" mode: all the reading has run, but describe the action instead
                # of performing it, so the user previews exactly what it would touch.
                res.shown = True
                res.ok = True
                res.output = self.hands.ui_describe(call.tool, dict(call.args)) if ui else describe(call, None)
                return res
            if call.tool in ("move_files", "trash_files"):
                self._bulk_guard(call.args.get("paths", []))
            if risk == "high":
                preview = None
                if call.tool == "forget" and hasattr(self.hands, "memory_preview"):
                    try:
                        preview = self.hands.memory_preview(call.args["query"])
                    except Exception:
                        preview = None
                summary = self.hands.ui_describe(call.tool, call.args) if ui else describe(call, preview)
                approved = self.confirmer.confirm(call, summary)
                if approved is None:
                    res.ok = False
                    res.blocked_reason = "declined by user"
                    return res
                res.confirmed = True
                if call.tool == "gmail_compose":  # an edit may drop files, never add new ones
                    approved["attachments"] = [a for a in approved.get("attachments") or []
                                               if a in (call.args.get("attachments") or [])]
                call = validate(ToolCall(call.tool, approved))
                res.args = dict(call.args)
                if call.tool in ("move_files", "trash_files"):
                    self._bulk_guard(call.args.get("paths", []))
            if ui:
                res.output = self.hands.ui(call.tool, dict(call.args))
            else:
                fn: Callable[..., Any] = getattr(self.hands, call.tool)
                res.output = fn(**call.args)
            res.executed = True
        except ValidationError as e:
            res.ok = False
            res.blocked_reason = f"invalid arguments: {e}"
        except ToolError as e:
            res.ok = False
            res.executed = True
            res.output = str(e)
        except Exception as e:  # a bug in a tool must not kill the server
            res.ok = False
            res.executed = True
            res.output = f"{type(e).__name__}: {e}"
        finally:
            res.latency_ms = (time.perf_counter() - started) * 1000
        return res
