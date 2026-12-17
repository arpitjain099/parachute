"""Newest / oldest file skill: "open the most recent screenshot in my downloads".

Small models tend to call list_folder and then guess a path, or stop after
listing. This is two fixed steps: list the folder sorted by age, open the first
entry that matches the kind asked for.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

from ..agent_types import AgentRunResult, ToolCall

if TYPE_CHECKING:
    from ..agent import Agent

_ORDER = {"newest": "newest", "latest": "newest", "most recent": "newest", "last": "newest", "recent": "newest",
          "oldest": "oldest", "first": "oldest", "most recently": "newest", "least recent": "oldest"}
_FOLDERS = {"downloads": "~/Downloads", "desktop": "~/Desktop", "documents": "~/Documents"}
# spoken noun -> (kind, name prefix); kind "" means any file
_WHAT = {
    "": ("", ""), "file": ("", ""), "thing": ("", ""), "download": ("", ""), "item": ("", ""),
    "pdf": ("pdf", ""), "screenshot": ("image", "screen"), "screen shot": ("image", "screen"),
    "image": ("image", ""), "photo": ("image", ""), "picture": ("image", ""), "video": ("video", ""),
    "recording": ("video", ""), "document": ("document", ""), "doc": ("document", ""),
    "spreadsheet": ("spreadsheet", ""), "presentation": ("presentation", ""), "installer": ("installer", ""),
    "dmg": ("installer", ""), "zip": ("archive", ""), "zip file": ("archive", ""), "archive": ("archive", ""),
}
_VERB = r"(?:open|show(?: me)?|pull up|bring up|launch)"
_WHAT_RX = r"(?P<what>[a-z ]+?)?s?"
PATTERNS = [
    # "open the most recent screenshot in my downloads", "open the oldest file on my desktop"
    re.compile(_VERB + r" (?:the |my )?(?P<order>newest|latest|most recent|last|recent|oldest|first|least recent)\s*"
               + _WHAT_RX + r"(?: i (?:downloaded|saved|got))? (?:in|on|from) (?:my |the )?(?P<folder>downloads|desktop|documents)(?: folder)?"),
    # "open the pdf i downloaded most recently", "open the last thing i downloaded"
    re.compile(_VERB + r" (?:the |my )?(?:(?P<order2>newest|latest|most recent|last|oldest|first) )?" + _WHAT_RX
               + r" (?:that )?i (?P<dl>downloaded|saved to (?:my |the )?desktop)(?: (?P<order>most recently|last|first))?"),
    # "open my latest download"
    re.compile(_VERB + r" (?:the |my )?(?P<order>newest|latest|most recent|last|oldest|first) (?P<what>download)s?"),
]


# spoken noun -> (kind, name prefix, extension)
_CLEAN_WHAT = {
    "installer": ("installer", "", ""), "dmg": ("installer", "", ".dmg"), "dmg file": ("installer", "", ".dmg"),
    "pkg": ("installer", "", ".pkg"), "screenshot": ("image", "screen", ""), "screen shot": ("image", "screen", ""),
    "zip": ("archive", "", ".zip"), "zip file": ("archive", "", ".zip"), "archive": ("archive", "", ""),
    "pdf": ("pdf", "", ""), "image": ("image", "", ""), "photo": ("image", "", ""), "video": ("video", "", ""),
    "screen recording": ("video", "screen", ""), "spreadsheet": ("spreadsheet", "", ""), "document": ("document", "", ""),
    "file": ("", "", ""), "thing": ("", "", ""), "anything": ("", "", ""), "download": ("", "", ""),
}
CLEAN = re.compile(
    r"(?P<verb>trash|delete|clean up|clear out|get rid of|remove|move) (?:all )?(?:of )?(?:the |my )?(?P<old>old |older |stale )?"
    r"(?P<what>[a-z0-9 -]+?) (?:in|from|on|out of) (?:my |the )?(?P<folder>downloads|desktop|documents)(?: folder)?"
    r"(?: (?:that are |which are )?older than (?P<n>\d{1,4}|[a-z -]+?) (?P<unit>days?|weeks?|months?))?"
    r"(?: (?:to|into) (?:a (?:new )?folder (?:called|named) |the )?(?P<dest>[a-z0-9 _-]+?)(?: folder)?)?")


def _what(phrase: str) -> Optional[Tuple[str, str, str, str]]:
    """(kind, prefix, ext, name term) for "old installers", "invoice pdfs", "screenshots"."""
    words = re.sub(r"^(?:the|a|an)\s+", "", phrase.strip()).split()
    for n in (2, 1):
        if len(words) < n:
            continue
        noun = " ".join(words[-n:])
        if noun not in _CLEAN_WHAT and noun.endswith("s") and noun[:-1] in _CLEAN_WHAT:
            noun = noun[:-1]
        if noun in _CLEAN_WHAT:
            term = " ".join(words[:-n])
            if len(term.split()) > 2:
                return None
            return _CLEAN_WHAT[noun] + (term,)
    return None


def parse_cleanup(cmd: str) -> Optional[Dict[str, Any]]:
    """What "trash the old installers in downloads" means, or None."""
    from ..text import words_to_number

    m = CLEAN.fullmatch(cmd)
    if not m:
        return None
    w = _what(m.group("what"))
    if w is None:
        return None
    kind, prefix, ext, term = w
    days: Optional[int] = None
    if m.group("n"):
        n = int(m.group("n")) if m.group("n").isdigit() else words_to_number(m.group("n"))
        if n is None:
            return None
        days = n * {"d": 1, "w": 7, "m": 30}[m.group("unit")[0]]
    elif m.group("old"):
        days = 30
    if not kind and not term and days is None:
        return None  # "trash the files in downloads" is the whole folder: refused elsewhere
    moving = m.group("verb") == "move"
    if moving != bool(m.group("dest")):
        return None
    return {"folder": _FOLDERS[m.group("folder")], "kind": kind, "prefix": prefix, "ext": ext, "term": term,
            "days": days, "dest": (m.group("dest") or "").strip()}


def _keep(it: Dict[str, Any], spec: Dict[str, Any]) -> bool:
    name = str(it.get("path", "")).rsplit("/", 1)[-1].lower()
    if it.get("kind") == "folder":
        return False
    if spec["kind"] and it.get("kind") != spec["kind"]:
        return False
    if spec["prefix"] and not name.startswith(spec["prefix"]):
        return False
    if spec["ext"] and not name.endswith(spec["ext"]):
        return False
    return not spec["term"] or spec["term"].replace(" ", "") in re.sub(r"[ _-]", "", name)


def cleanup(agent: "Agent", cmd: str, res: AgentRunResult) -> bool:
    from ..agent import summarize

    spec = parse_cleanup(cmd)
    if spec is None:
        return False
    folder, days, dest = spec["folder"], spec["days"], spec["dest"]
    res.source = "skill:files"
    args: Dict[str, Any] = {"path": folder}
    if days is not None:
        args["older_than_days"] = days
    r = agent.exec_call(ToolCall("list_folder", args), res)
    if not r.ok:
        res.message = str(r.output or r.blocked_reason or "Couldn't read that folder.")
        return True
    items = (r.output or {}).get("items", []) if isinstance(r.output, dict) else []
    paths = [it["path"] for it in items if _keep(it, spec)]
    if not paths:
        res.message = f"Nothing like that in {folder.replace('~/', '')}" + (f" older than {days} days." if days else ".")
        return True
    if dest:
        dest_path = dest if dest.startswith(("~", "/")) else f"{folder}/{dest}"
        call = ToolCall("move_files", {"paths": paths, "destination": dest_path})
    else:
        call = ToolCall("trash_files", {"paths": paths})
    t = agent.exec_call(call, res)  # high risk: the confirm card lists every file
    if t.blocked_reason == "declined by user":
        res.message = "Cancelled."
    elif not t.ok:
        res.message = str(t.blocked_reason or t.output)
    else:
        res.message = summarize(AgentRunResult(utterance=cmd, source="", results=[t]))
    return True


def parse(cmd: str) -> Optional[Tuple[str, str, str, str]]:
    """(folder, sort, kind, name_prefix) or None."""
    for rx in PATTERNS:
        m = rx.fullmatch(cmd)
        if not m:
            continue
        gd = m.groupdict()
        order = gd.get("order") or gd.get("order2")
        if not order:
            continue
        what = (gd.get("what") or "").strip()
        what = re.sub(r"^(?:the|a|an)\s+", "", what)
        if what not in _WHAT and what.endswith("s") and what[:-1] in _WHAT:
            what = what[:-1]
        if what not in _WHAT:
            return None
        folder = gd.get("folder") or ("desktop" if "desktop" in (gd.get("dl") or "") else "downloads")
        kind, prefix = _WHAT[what]
        return _FOLDERS[folder], _ORDER[order], kind, prefix
    return None


def run(agent: "Agent", cmd: str, res: AgentRunResult) -> bool:
    parsed = parse(cmd)
    if parsed is None:
        return False
    folder, sort, kind, prefix = parsed
    res.source = "skill:files"
    r = agent.exec_call(ToolCall("list_folder", {"path": folder, "sort": sort}), res)
    if not r.ok:
        res.message = str(r.output or r.blocked_reason or "Couldn't read that folder.")
        return True
    items = (r.output or {}).get("items", []) if isinstance(r.output, dict) else []
    for it in items:
        name = str(it.get("path", "")).rsplit("/", 1)[-1].lower()
        if it.get("kind") == "folder":
            continue
        if kind and it.get("kind") != kind and not (kind == "document" and it.get("kind") == "pdf"):
            continue
        if prefix and not name.startswith(prefix):
            continue
        o = agent.exec_call(ToolCall("open_file", {"path": it["path"]}), res)
        res.message = f"Opened {it['path'].rsplit('/', 1)[-1]}." if o.ok else str(o.output or o.blocked_reason)
        return True
    noun = next((k for k, v in _WHAT.items() if v == (kind, prefix) and k), "file")
    res.message = f"No {noun} in {folder.replace('~/', '')}."
    return True
