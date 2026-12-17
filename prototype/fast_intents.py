"""Stage 2 of the router: common phrases straight to tool calls, no LLM.

Anything not matched with confidence returns None and falls through to skills
and then the model. A wrong fast match is worse than a slow correct one, so
patterns are anchored and app names must resolve to an installed app.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from .agent_types import ToolCall
from .apps import AppIndex
from .text import CANCEL_PHRASES, words_to_number
from .tools import FOLDER_ALIASES

WEB_APPS = {
    "gmail": "https://mail.google.com",
    "google mail": "https://mail.google.com",
    "google calendar": "https://calendar.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com",
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://twitter.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "hibob": "https://app.hibob.com",
    "hi bob": "https://app.hibob.com",
    "chatgpt": "https://chatgpt.com",
    "chat gpt": "https://chatgpt.com",
    "amazon": "https://www.amazon.com",
    "netflix": "https://www.netflix.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "wikipedia": "https://www.wikipedia.org",
    "google": "https://www.google.com",
    "google maps": "https://maps.google.com",
    "outlook web": "https://outlook.office.com",
    "jira": "https://www.atlassian.com/software/jira",
}

DOMAIN = re.compile(r"^(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?$")
NUMBER = r"(\d{1,3}|(?:a |one )?hundred|(?:twenty|thirty|forty|fourty|fifty|sixty|seventy|eighty|ninety)(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen)"

FILE_NOUNS = r"(pdfs?|files?|documents?|docs?|spreadsheets?|presentations?|slides|screenshots?|images?|photos?|pictures?)"
KIND_BY_NOUN = {"pdf": "pdf", "screenshot": "image", "image": "image", "photo": "image", "picture": "image",
                "spreadsheet": "spreadsheet", "presentation": "presentation", "slides": "presentation",
                "document": "document", "doc": "document"}


@dataclass
class FastResult:
    calls: List[ToolCall] = field(default_factory=list)
    cancel: bool = False
    note: str = ""


def _strip_article(s: str) -> str:
    return re.sub(r"^(?:up |the |my |a |an )+", "", s.strip()).strip()


def _folder(target: str) -> Optional[str]:
    t = _strip_article(target)
    t = re.sub(r"\s+(?:folder|directory)$", "", t)
    return FOLDER_ALIASES.get(t)


def match_open(target: str, apps: AppIndex) -> Optional[ToolCall]:
    t = _strip_article(target)
    t = re.sub(r"\s+(?:app|application|website|site|in (?:the )?browser)$", "", t).strip()
    if not t:
        return None
    folder = _folder(t)
    if folder:
        return ToolCall("open_file", {"path": folder})
    if DOMAIN.match(t):
        return ToolCall("open_url", {"url": t})
    app = apps.resolve(t)
    if app:
        return ToolCall("open_app", {"name": app})
    if t in WEB_APPS:
        return ToolCall("open_url", {"url": WEB_APPS[t]})
    return None


def _volume(t: str) -> Optional[ToolCall]:
    if re.fullmatch(r"(?:mute|silence)(?: (?:it|the )?(?:sound|audio|volume|computer|mac|speakers))?", t):
        return ToolCall("set_volume", {"change": "mute"})
    if re.fullmatch(r"unmute(?: (?:it|the )?(?:sound|audio|volume|computer|mac|speakers))?", t):
        return ToolCall("set_volume", {"change": "unmute"})
    if re.fullmatch(r"(?:(?:turn|set) (?:the )?)?volume (?:all the way )?(?:to )?(?:max(?:imum)?|full)|max(?:imum)? volume|full volume", t):
        return ToolCall("set_volume", {"level": 100})
    m = re.fullmatch(r"(?:(?:set|turn|change|put) )?(?:the )?(?:volume|sound)(?: level)?(?: (?:to|at|up to|down to))? " + NUMBER + r"(?: ?%| percent)?", t)
    if m:
        n = words_to_number(m.group(1))
        if n is not None:
            return ToolCall("set_volume", {"level": max(0, min(100, n))})
    if re.fullmatch(r"(?:(?:turn|crank|bump) )?(?:the )?(?:volume|sound|it|music) up(?: a bit| a little)?|louder|volume up|increase (?:the )?volume|make it louder", t):
        return ToolCall("set_volume", {"change": "up"})
    if re.fullmatch(r"(?:turn )?(?:the )?(?:volume|sound|it|music) down(?: a bit| a little)?|quieter|softer|volume down|lower (?:the )?volume|decrease (?:the )?volume|make it quieter", t):
        return ToolCall("set_volume", {"change": "down"})
    return None


def _media(t: str) -> Optional[ToolCall]:
    if re.fullmatch(r"(?:play|resume|start|unpause)(?: (?:the |some |my )?(?:music|song|track|playback|audio))?|play music|resume playback", t):
        return ToolCall("media_control", {"action": "play"})
    if re.fullmatch(r"(?:pause|stop)(?: (?:the |my )?(?:music|song|track|playback|audio))?|pause it|pause playback", t) and t != "stop":
        return ToolCall("media_control", {"action": "pause"})
    if re.fullmatch(r"(?:next|skip)(?: (?:this|the))?(?: song| track| one)?|(?:play )?(?:the )?next (?:song|track)|skip (?:to )?(?:the )?next(?: song| track)?", t):
        return ToolCall("media_control", {"action": "next"})
    if re.fullmatch(r"(?:previous|last)(?: song| track)|(?:go )?back (?:a|one) (?:song|track)|(?:go )?back to the (?:last|previous) (?:song|track)|(?:play )?(?:the )?previous (?:song|track)|previous", t):
        return ToolCall("media_control", {"action": "previous"})
    return None


_HOURS = {w: n for w, n in [("one", 1), ("two", 2), ("three", 3), ("four", 4), ("five", 5), ("six", 6), ("seven", 7),
                             ("eight", 8), ("nine", 9), ("ten", 10), ("eleven", 11), ("twelve", 12)]}


def _spoken_times(s: str) -> str:
    """'at three pm' -> 'at 3 pm', 'tonight at eight' -> 'tonight at 8 pm'."""
    s = re.sub(r"\b(at|by|around) (" + "|".join(_HOURS) + r")(?: (thirty|fifteen|forty five|o'clock))?\b",
               lambda m: f"{m.group(1)} {_HOURS[m.group(2)]}" + {"thirty": ":30", "fifteen": ":15", "forty five": ":45"}.get(m.group(3) or "", ""), s)
    s = re.sub(r"\b(tonight|this evening|this afternoon) at (\d{1,2})(:\d{2})?\b(?! ?[ap]\.?m)",
               lambda m: f"{m.group(1)} at {m.group(2)}{m.group(3) or ''} pm" if int(m.group(2)) < 12 else m.group(0), s)
    s = re.sub(r"\bat (\d{1,2})(:\d{2})? (tonight|this evening)\b",
               lambda m: f"at {m.group(1)}{m.group(2) or ''} pm {m.group(3)}" if int(m.group(1)) < 12 else m.group(0), s)
    return s


def _reminder(t: str, now: datetime) -> Optional[FastResult]:
    m = re.fullmatch(r"(?:remind me|set (?:a |me a )?reminder|add (?:a )?reminder|create (?:a )?reminder|make (?:a )?reminder)(?: (?:to|about|for|that))? (.+)", t)
    if not m:
        return None
    rest = _spoken_times(m.group(1).strip())
    note = ""
    rec = re.search(r"\s*\bevery\b.*$", rest)
    if rec:
        rest = rest[: rec.start()].strip()
        note = "Repeating reminders aren't supported yet, so I added one reminder."
    due = ""
    lead = re.match(r"(in \S+ (?:minutes?|mins?|hours?|hrs?|days?|weeks?)|tomorrow(?: (?:morning|afternoon|evening|at \S+(?: ?[ap]\.?m\.?)?))?|tonight|at \d{1,2}(?::\d{2})? ?(?:[ap]\.?m\.?)?)\s+(?:to |that |about )?(.+)", rest)
    if lead:
        due, rest = lead.group(1), lead.group(2)
    else:
        tail = re.search(r"\s+((?:at|by|on|in|this|next|tomorrow|tonight|before|after)\b.*|(?:today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b.*)$", rest)
        if tail:
            candidate = tail.group(1)
            if re.search(r"\d|tomorrow|tonight|today|morning|noon|evening|afternoon|monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|minute|hour", candidate):
                due, rest = candidate, rest[: tail.start()]
    title = rest.strip()
    title = re.sub(r"^(?:to|that i need to|that i have to|i need to|i have to)\s+", "", title)
    if not title:
        return None
    args = {"title": title[0].upper() + title[1:]}
    if due:
        from .tools_mac import parse_due

        when = parse_due(re.sub(r"^(?:at|on|by)\s+", "", due), now)
        args["due"] = when.isoformat(timespec="minutes") if when else due
    return FastResult([ToolCall("create_reminder", args)], note=note)


MESSAGING_APPS = r"(telegram|whatsapp|messages|imessage|signal|slack|teams|microsoft teams|facetime|zoom)"
FOLDER_WORDS = r"(?P<folder>downloads?|documents|docs|desktop|home(?: folder)?|pictures|movies|videos|music folder|applications)"


def _list_folder(t: str) -> Optional[ToolCall]:
    m = re.fullmatch(r"(?:list|show(?: me)?|what(?:'s| is)|whats|tell me what(?:'s| is)|check)(?: me)?(?: what(?:'s| is))?"
                     r"(?: all)?(?: the| my)?(?: (?P<old>old|older|stale))?(?: files| stuff| things)?"
                     r"(?: (?:in|on|inside))?(?: the| my)? " + FOLDER_WORDS + r"(?: folder)?"
                     r"(?: (?:older than|from more than|not touched in) (?P<days>\S+(?: \S+)?) days?(?: old| ago)?)?", t)
    if not m:
        return None
    folder = m.group("folder")
    args = {"path": FOLDER_ALIASES.get(folder, "~/" + folder.title())}
    days = words_to_number(m.group("days")) if m.group("days") else None
    if days is not None:
        args["older_than_days"] = days
    elif m.group("old"):
        args["older_than_days"] = 30
    return ToolCall("list_folder", args)


# ---------------------------------------------------------------- memory

_KEY = r"[a-z][a-z' -]{0,30}?"
KNOWN_KEYS = (r"(?:full name|first name|last name|name|e-?mail(?: address)?|work e-?mail|phone(?: number)?|mobile(?: number)?|"
              r"cell(?: number)?|address|home address|birthday)")
MEMORY_START = re.compile(r"^(?:remember|make a note|forget|delete|remove|erase|clear|wipe|what do you remember|"
                          r"what(?:'s| is) my " + KNOWN_KEYS + r"\b|my \S+(?: \S+){0,3} is .+ remember (?:that|this|it)$)")


def _original_case(value: str, raw: str, title: bool = False) -> str:
    """The speaker's own capitalization for a value matched in lowercased text."""
    flat = re.sub(r"\s+", " ", raw.replace("\u2019", "'"))
    i = flat.lower().find(value.lower()) if raw else -1
    if i >= 0:
        return flat[i:i + len(value)]
    return value.title() if title else value


def _remember(t: str, raw: str) -> Optional[FastResult]:
    suffix = re.search(r"\s+(?:and )?remember (?:that|this|it)$", t)
    if suffix:  # "my name is arpit jain, remember that"
        t = "remember " + t[:suffix.start()]
    m = re.fullmatch(r"(?:remember|make a note)(?: that)? (?:my )?(?P<subj>[a-z][a-z .'-]{0,40}?)'s (?P<key>" + _KEY + r") (?:is|are) (?P<value>.+)", t)
    if m and not re.search(r"\b(?:is|are)\b", m.group("subj")):
        subject = m.group("subj").strip()
    else:
        m = re.fullmatch(r"(?:remember|make a note)(?: that)? my (?P<key>" + _KEY + r") (?:is|are) (?P<value>.+)", t)
        subject = "me"
    if not m:
        return None
    key = m.group("key").strip()
    value = _original_case(m.group("value").strip(), raw, title=key in ("name", "full name", "first name", "last name"))
    if subject != "me":
        subject = _original_case(subject, raw, title=True) if raw else subject
    return FastResult([ToolCall("remember", {"subject": subject, "key": key, "value": value})])


def _memory(t: str, raw: str) -> Optional[FastResult]:
    r = _remember(t, raw)
    if r:
        return r
    m = re.fullmatch(r"what do you remember(?: about (?P<q>.+))?", t)
    if m:
        return FastResult([ToolCall("recall", {"query": (m.group("q") or "").strip()})])
    m = re.fullmatch(r"(?:what(?:'s| is)|tell me|show me|read me|say) my (?P<key>" + KNOWN_KEYS + r")(?: again)?", t)
    if m:
        return FastResult([ToolCall("recall", {"query": "my " + m.group("key")})])
    if re.fullmatch(r"(?:forget|erase|wipe|clear|delete) (?:everything|all)(?: (?:you (?:know|remember)|about me|of it|in (?:your )?memory|from (?:your )?memory))?"
                    r"|(?:clear|wipe|erase|reset) (?:your |my |the )?memory", t):
        return FastResult([ToolCall("forget", {"query": "everything"})])
    m = (re.fullmatch(r"(?:forget|delete|remove|erase) (?P<q>.+?) (?:from|in) (?:your |my |the )?memory", t)
         or re.fullmatch(r"forget (?:everything )?(?:you (?:know|remember) )?(?:about )?(?P<q>.+)", t))
    if m:
        q = m.group("q").strip()
        if q in ("it", "that", "this", "them", "everything") or len(q.split()) > 5:
            return None
        return FastResult([ToolCall("forget", {"query": q})])
    return None


def match_single(t: str, apps: AppIndex, now: datetime, raw: str = "") -> Optional[FastResult]:
    if t in CANCEL_PHRASES:
        return FastResult(cancel=True)
    mem = _memory(t, raw)
    if mem:
        return mem
    if re.fullmatch(r"undo(?: (?:that|it|this|the last (?:thing|action|move|change|step)|what you just did))?"
                    r"|put (?:it|them|those(?: files)?|that|the files|everything) back", t):
        return FastResult([ToolCall("undo_last", {})])

    if re.fullmatch(r"(?:what(?:'s| is| are)|show(?: me)?|list|read(?: me)?|tell me|check|open)(?: (?:on|in))? my (?:reminders|to ?dos?|todo list|to do list)(?: list)?"
                    r"|(?:show|list|read)(?: me)? (?:my |the )?reminders|my reminders|what do i (?:need|have) to do(?: today)?", t):
        return FastResult([ToolCall("list_reminders", {})])
    m = re.fullmatch(r"what(?:'s| is) (?:on|in) my (.+?) list", t)
    if m and m.group(1) not in ("reminders", "to do", "todo"):
        return FastResult([ToolCall("list_reminders", {"list": m.group(1)})])

    call = _list_folder(t)
    if call:
        return FastResult([call])

    m = re.fullmatch(r"(?:find|look up|search for|look for|open a chat with|message|text) (.+?) (?:on|in) " + MESSAGING_APPS, t)
    if m:
        app = apps.resolve(m.group(2))
        if app:
            return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()}), ToolCall("open_app", {"name": app})])

    m = re.fullmatch(r"(?:look up|find|search for|search) (.+?) in (?:my )?(?:contacts|address book)", t)
    if m:
        return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()})])
    m = re.fullmatch(r"(?:do i have|what(?:'s| is)|find|get(?: me)?) (?:an? |the )?(?:e-?mail(?: address)?|phone(?: number)?|number|contact(?: info| details)?) for (.+)", t)
    if m:
        return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()})])

    for fn in (_volume, _media):
        call = fn(t)
        if call:
            return FastResult([call])

    m = re.fullmatch(r"(?:open|launch|start|run|switch to|go to|bring up|pull up|fire up|show me|show|navigate to|take me to)\s+(.+)", t)
    if m:
        call = match_open(m.group(1), apps)
        if call:
            return FastResult([call])

    m = re.fullmatch(r"(?:quit|close|exit|kill|shut down|shutdown)\s+(.+?)(?: app)?", t)
    if m:
        target = _strip_article(m.group(1))
        app = apps.resolve(target)
        if app:
            return FastResult([ToolCall("quit_app", {"name": app})])

    m = re.fullmatch(r"(?:find|search for|look for|locate) (?:all )?(?:the )?(?:files?|documents?|pdfs?) (?:named|called|with|about|containing|that mention) (.+?)(?: in (?:the|their) name)?", t)
    if m:
        args = {"query": m.group(1).strip()}
        if "pdf" in t.split(" with ")[0]:
            args["kind"] = "pdf"
        return FastResult([ToolCall("search_files", args)])

    m = re.fullmatch(r"(?:find|locate|where(?:'s| is| are)|search for|look for)(?: (?:my|the|all|all my|all the))?\s+(.+?)\s+" + FILE_NOUNS, t)
    if m and len(m.group(1)) <= 40:
        noun = m.group(2).rstrip("s") if m.group(2) != "slides" else "slides"
        args = {"query": m.group(1).strip()}
        kind = KIND_BY_NOUN.get(noun)
        if kind:
            args["kind"] = kind
        return FastResult([ToolCall("search_files", args)])

    m = re.fullmatch(r"(?:google|search (?:the web|the internet|online|google|duckduckgo) for|search (?:the web|online|google) |web search(?: for)?|look up online|bing|search for)\s*(.+)", t)
    if m and m.group(1).strip() and not re.search(r"\b(?:e-?mails?|inbox|gmail|contacts?)\b", t):
        return FastResult([ToolCall("web_search", {"query": m.group(1).strip()})])
    m = re.fullmatch(r"look up ((?:how|what|why|where|when|who|which|the best|best|recipes?|directions|reviews)\b.+)", t)
    if m:
        return FastResult([ToolCall("web_search", {"query": m.group(1).strip()})])

    r = _reminder(t, now)
    if r:
        return r

    m = re.fullmatch(r"(?:what(?:'s| is)|find|look up|get(?: me)?|give me|show me)\s+(.+?)(?:'s|s'|s)? (?:e-?mail|email address|phone|phone number|number|mobile|contact(?: info| details)?|address)(?: address)?", t)
    if m:
        return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()})])
    # A bare app name ("safari", "zoom") opens it. Exact names only: no fuzzy guesses.
    if 0 < len(t.split()) <= 2:
        app = apps.resolve(t, cutoff=0.95)
        if app:
            return FastResult([ToolCall("open_app", {"name": app})])
    return None


def match(text: str, apps: AppIndex, now: Optional[datetime] = None, raw: str = "") -> Optional[FastResult]:
    """text must already be normalized (text.normalize). raw is the original
    utterance, used only to keep the speaker's capitalization in remembered values."""
    now = now or datetime.now()
    t = text.strip()
    if not t:
        return None
    # "open spotify and play", "mute and open zoom": only when every part matches.
    # Tried first so "google X and open calendar" is not one long search.
    if MEMORY_START.match(t):
        return match_single(t, apps, now, raw)  # facts can contain "and"; never split them
    parts = re.split(r"\s+(?:and then|and also|then|and)\s+", t)
    if 1 < len(parts) <= 3:
        calls: List[ToolCall] = []
        notes = []
        for p in parts:
            r = match_single(p.strip(), apps, now)
            if not r or r.cancel:
                calls = []
                break
            calls.extend(r.calls)
            if r.note:
                notes.append(r.note)
        if calls:
            return FastResult(calls, note=" ".join(notes))
    single = match_single(t, apps, now)
    if single is not None:
        return single
    # "set the volume to twenty, open zoom, and quit slack": commas are gone
    # after normalize, so also split before each command verb.
    parts = [p for p in re.split(r"\s+(?:and\s+)?(?=(?:open|quit|close|launch|mute|unmute|pause|resume|play|"
                                 r"set the volume|turn (?:it|the volume)|go to|google|remind me)\b)", t) if p]
    if 1 < len(parts) <= 3:
        calls = []
        for p in parts:
            r = match_single(p.strip(), apps, now)
            if not r or r.cancel:
                return None
            calls.extend(r.calls)
        return FastResult(calls)
    return None
