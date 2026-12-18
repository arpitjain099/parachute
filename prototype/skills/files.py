"""Newest / oldest file skill: "open the most recent screenshot in my downloads".

Small models tend to call list_folder and then guess a path, or stop after
listing. This is two fixed steps: list the folder sorted by age, open the first
entry that matches the kind asked for.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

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
    # "move the pdfs in downloads to documents and then open finder": a second request, not a folder name
    if re.search(r"\b(?:and|then)\b", (m.group("what") or "") + " " + (m.group("dest") or "")):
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


_EXT = r"\.(?:txt|pdf|docx?|xlsx?|pptx?|csv|png|jpe?g|heic|gif|zip|md|key|pages|numbers|dmg|pkg|mov|mp4|mp3)"


def parse_trash_named(cmd: str) -> Optional[str]:
    """'throw the notes.txt file in the trash', 'delete my old resume pdf' -> the file phrase."""
    from .gmail import _ANY_FILE

    phrase = (r"(?P<phrase>(?:(?:my|the|that|this) )?[a-z0-9 .'_-]*?" + _EXT + r"|(?:my|the|that|this) [a-z0-9 .'_-]*?\b"
              + _ANY_FILE + r")(?: file)?")
    for rx in (r"(?:trash|delete|bin|toss|remove|get rid of|throw away|throw out) " + phrase,
               r"(?:throw|toss|put|move|drag) " + phrase + r" (?:in|into|to) the (?:trash|bin|garbage)",
               r"(?:throw|toss) " + phrase + r" (?:away|out)"):
        m = re.fullmatch(rx, cmd)
        if m:
            return None if _several(m.group("phrase")) else m.group("phrase")
    return None


def _several(phrase: str) -> bool:
    """'my resume and the cover letter': two files, and one lookup would find only one."""
    return bool(re.search(r"\b(?:and|then)\b", phrase))


def parse_move_named(cmd: str) -> Optional[Tuple[str, str]]:
    """'put that zip file on my desktop', 'move my resume to documents' -> (file phrase, folder)."""
    from .gmail import _ANY_FILE

    m = re.fullmatch(r"(?:put|move|drop|stick) (?P<phrase>(?:my|the|that|this) [a-z0-9 .'_-]*?(?:\b" + _ANY_FILE + r"\b|"
                     + _EXT + r"|\bzip))(?: file)? (?:on|to|in|into|onto) (?:my |the )?(?P<folder>desktop|documents|downloads)(?: folder)?", cmd)
    if not m or _several(m.group("phrase")):
        return None
    return m.group("phrase"), _FOLDERS[m.group("folder")]


def move_named(agent: "Agent", cmd: str, res: AgentRunResult) -> bool:
    parsed = parse_move_named(cmd)
    if parsed is None:
        return False
    phrase, folder = parsed
    res.source = "skill:files"
    paths, why = find_file(agent, phrase, res)
    if not paths:
        res.message = why
        return True
    paths = [p for p in paths if p.rsplit("/", 1)[0] != folder]
    if not paths:
        res.message = f"That is already in {folder.replace('~/', '')}."
        return True
    r = agent.exec_call(ToolCall("move_files", {"paths": paths, "destination": folder}), res)
    if r.blocked_reason == "declined by user":
        res.message = "Cancelled."
    elif r.ok:
        res.message = (f"Moved {', '.join(p.rsplit('/', 1)[-1] for p in paths)} to {folder.replace('~/', '')}. "
                       "Say 'undo' to put " + ("them" if len(paths) > 1 else "it") + " back.")
    else:
        res.message = str(r.blocked_reason or r.output)
    return True


def trash_named(agent: "Agent", cmd: str, res: AgentRunResult) -> bool:
    phrase = parse_trash_named(cmd)
    if phrase is None:
        return False
    res.source = "skill:files"
    paths, why = find_file(agent, phrase, res)
    if not paths:
        res.message = why
        return True
    r = agent.exec_call(ToolCall("trash_files", {"paths": paths}), res)
    if r.blocked_reason == "declined by user":
        res.message = "Cancelled."
    elif r.ok:
        res.message = "Moved " + ", ".join(p.rsplit("/", 1)[-1] for p in paths) + " to the Trash. Say 'undo' to put " + ("them" if len(paths) > 1 else "it") + " back."
    else:
        res.message = str(r.blocked_reason or r.output)
    return True


def parse_open_named(cmd: str) -> Optional[str]:
    """'open my resume' / 'pull up the budget spreadsheet' -> the file phrase, else None.
    Only phrases that end in a file noun, so 'open my email' or 'open the door' stay out."""
    from .gmail import _ANY_FILE

    m = re.fullmatch(_VERB + r" (?P<phrase>(?:my|the|our) [a-z0-9 .'-]*?\b" + _ANY_FILE + r")", cmd)
    if not m or _several(m.group("phrase")):
        return None
    kind, terms = _terms(re.sub(r"^(?:my|the|our)\s+", "", m.group("phrase")))
    return m.group("phrase") if terms or kind else None


def open_named(agent: "Agent", cmd: str, res: AgentRunResult) -> bool:
    phrase = parse_open_named(cmd)
    if phrase is None:
        return False
    res.source = "skill:files"
    paths, why = find_file(agent, phrase, res)
    if not paths:
        res.message = why
        return True
    opened = []
    for p in paths[:3]:
        o = agent.exec_call(ToolCall("open_file", {"path": p}), res)
        if not o.ok:
            res.message = str(o.output or o.blocked_reason)
            return True
        opened.append(p.rsplit("/", 1)[-1])
    res.message = "Opened " + ", ".join(opened) + "."
    return True


# ---------------------------------------------------------------- one file from a phrase

_NOUN_KIND = {
    "pdf": "pdf", "doc": "document", "document": "document", "word doc": "document", "spreadsheet": "spreadsheet",
    "sheet": "spreadsheet", "excel": "spreadsheet", "deck": "presentation", "slides": "presentation",
    "slide deck": "presentation", "presentation": "presentation", "powerpoint": "presentation", "photo": "image",
    "picture": "image", "image": "image", "screenshot": "image", "zip": "archive", "video": "video",
}
_FILLER = {"my", "the", "a", "an", "this", "that", "our", "latest", "file", "files", "from", "for", "of", "about",
           "called", "named", "in", "on", "with", "version", "copy", "and"}


def _terms(phrase: str) -> Tuple[str, List[str]]:
    """('pdf', ['march', 'invoice']) from 'the march invoice pdf'."""
    words = phrase.lower().replace("-", " ").split()
    kind = ""
    for n in (2, 1):
        if len(words) >= n and " ".join(words[-n:]) in _NOUN_KIND:
            kind = _NOUN_KIND[" ".join(words[-n:])]
            if " ".join(words[-n:]) != "screenshot":
                words = words[:-n]
            break
    terms = [w for w in words if w not in _FILLER and len(w) > 1]
    return kind, terms


# "this", "these files", "the selected file", "what i selected": the Finder selection
SELECTION = re.compile(r"(?:this|these|those)(?: (?:file|files|one|ones|document|documents|pdf|pdfs|photo|photos|picture|pictures|image|images))?"
                       r"|(?:the |my )?(?:selected|highlighted) (?:file|files|items?|ones?|documents?|photos?)|(?:the |my )?selection"
                       r"|(?:what|everything|the files?|the ones?) i(?:'ve| have)? (?:selected|highlighted)")


def selected_files(agent: "Agent", res: AgentRunResult) -> Tuple[List[str], str]:
    from ..tools import attachment_problem

    r = agent.exec_call(ToolCall("finder_selection", {}), res)
    out = r.output if r.ok and isinstance(r.output, dict) else {}
    if not r.ok:
        return [], str(r.output or r.blocked_reason or "I couldn't read the Finder selection.")
    if out.get("note"):
        return [], "I can only send what is selected in Finder. Click the file in Finder, then say it again."
    files = [f["path"] for f in out.get("files", []) if f.get("kind") not in ("folder", "app")]
    if not files:
        return [], "Nothing is selected in Finder. Select the file first, then say it again."
    bad = [p for p in files if attachment_problem(p)]
    if bad:
        return [], f"I won't attach {bad[0].rsplit('/', 1)[-1]}: " + str(attachment_problem(bad[0]))
    return files[:5], ""


def find_file(agent: "Agent", phrase: str, res: AgentRunResult) -> Tuple[List[str], str]:
    """Paths for 'my resume', 'the march invoice', 'the latest screenshot', 'the
    invoices' (plural: every match, up to 5), or ([], why). Asks the user to pick
    when several files fit a singular phrase equally well."""
    from ..tools import attachment_problem

    if SELECTION.fullmatch(phrase.strip().lower()):
        return selected_files(agent, res)
    phrase = re.sub(r"^(?:my|the|this|that|our|a|an)\s+", "", phrase.strip().lower())
    order = re.match(r"(?:newest|latest|most recent|last|recent|oldest) ", phrase)
    if order:  # "the latest screenshot (on my desktop)": newest by age, not by name
        m = re.match(r"(?P<rest>.+?)(?: (?:in|on|from) (?:my |the )?(?P<folder>downloads|desktop|documents))?$", phrase)
        spec = parse("open the " + m.group("rest") + " in my " + (m.group("folder") or "downloads"))
        if spec is not None:
            folders = [spec[0]] if m.group("folder") else ["~/Desktop", "~/Downloads", "~/Documents"]
            best = None
            for folder in folders:
                r = agent.exec_call(ToolCall("list_folder", {"path": folder, "sort": spec[1]}), res)
                items = (r.output or {}).get("items", []) if r.ok and isinstance(r.output, dict) else []
                for it in items:
                    name = str(it.get("path", "")).rsplit("/", 1)[-1].lower()
                    if it.get("kind") == "folder" or (spec[2] and it.get("kind") != spec[2]) or (spec[3] and not name.startswith(spec[3])):
                        continue
                    newer = spec[1] == "newest"
                    if best is None or (it.get("age_days", 0) < best.get("age_days", 0)) == newer:
                        best = it
                    break
            if best:
                return [best["path"]], ""
            return [], f"I couldn't find {phrase}."

    kind, terms = _terms(phrase)
    if not terms and not kind:
        return [], f"I couldn't tell which file '{phrase}' means."
    key = max(terms, key=len) if terms else kind
    args: Dict[str, Any] = {"query": key}
    if kind:
        args["kind"] = kind
    r = agent.exec_call(ToolCall("search_files", args), res)
    files = (r.output or {}).get("files", []) if r.ok and isinstance(r.output, dict) else []
    files = [f for f in files if f.get("kind") not in ("folder", "app") and not attachment_problem(f["path"])]

    def score(f: Dict[str, Any]) -> int:
        name = re.sub(r"[ _-]", "", f["path"].rsplit("/", 1)[-1].lower())
        return sum(1 for t in terms if t.rstrip("s") in name)

    if terms:
        top = max((score(f) for f in files), default=0)
        files = [f for f in files if score(f) == top and top > 0]
    if not files and terms:
        # Spotlight can lag a minute behind a fresh download: look at the usual folders by name.
        for folder in ("~/Downloads", "~/Desktop", "~/Documents"):
            lr = agent.exec_call(ToolCall("list_folder", {"path": folder, "sort": "newest"}), res)
            items = (lr.output or {}).get("items", []) if lr.ok and isinstance(lr.output, dict) else []
            files += [it for it in items if it.get("kind") not in ("folder", "app") and score(it) == len(terms)
                      and (not kind or it.get("kind") == kind) and not attachment_problem(it["path"])]
    if not files:
        return [], f"I couldn't find a file for '{phrase}'."
    plural = bool(terms) and terms[-1].endswith("s") and not terms[-1].endswith(("ss", "us"))
    if len(files) == 1 or plural:
        return [f["path"] for f in files[:5]], ""
    options = [f["path"] for f in files[:6]]
    pick = agent.runner.asker.choose(f"Which file did you mean by \u201c{phrase}\u201d?", options)
    res.asked_user = True
    if not pick:
        return [], "Cancelled."
    return [pick], ""
