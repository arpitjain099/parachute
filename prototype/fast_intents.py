"""Stage 2 of the router: common phrases straight to tool calls, no LLM.

Anything not matched with confidence returns None and falls through to skills
and then the model. A wrong fast match is worse than a slow correct one, so
patterns are anchored and app names must resolve to an installed app.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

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


# "... and text it to sarah", "... then open slack", "... and if so reply": a second request
# after the part a rule understands. A rule that would fold it into a title, query, name or
# value steps aside instead, so the model reads the whole sentence.
CLAUSE_VERBS = ("add", "archive", "ask", "attach", "book", "buy", "call", "cancel", "cc", "check", "close", "copy", "create",
                "delete", "do", "download", "e-?mail", "facetime", "find", "forward", "go", "google", "include", "invite",
                "join", "launch", "let", "look", "make", "mark", "message", "move", "mute", "open", "order", "paste", "pause",
                "play", "post", "print", "put", "quit", "read", "remember", "remind", "rename", "reply", "request", "save",
                "say", "schedule", "search", "send", "set", "share", "should", "show", "sign", "start", "stop", "switch",
                "take", "tell", "text", "trash", "turn", "type", "unmute", "unzip", "upload", "write", "zip")


def has_extra_clause(s: str, skip: Tuple[str, ...] = ()) -> bool:
    verbs = "|".join(v for v in CLAUSE_VERBS if v not in skip)
    return bool(re.search(r"\b(?:and|then)(?: also| then)? (?:" + verbs + r")\b|\b(?:and )?if (?:so|not)\b", s))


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


def _names_app(query: str, apps: AppIndex) -> bool:
    """'flights to tokyo in safari', 'laptops on amazon': the search was asked of a named app
    or site, which a plain web search would drop."""
    m = re.search(r"\b(?:in|on|using|with|via) (?:the )?([a-z0-9.' ]+?)(?: app| website| site)?$", query)
    if not m:
        return False
    words = m.group(1).split()
    for n in range(min(3, len(words)), 0, -1):
        name = " ".join(words[-n:])
        if name in ("google", "the web", "web", "internet", "online") or len(name) < 3:
            continue
        if name in WEB_APPS or DOMAIN.match(name) or apps.resolve(name, cutoff=0.95):
            return True
    return False


def _volume(t: str) -> Optional[ToolCall]:
    if re.fullmatch(r"(?:mute|silence)(?: (?:it|everything|(?:the )?(?:sound|audio|volume|computer|mac|speakers)))?", t):
        return ToolCall("set_volume", {"change": "mute"})
    if re.fullmatch(r"unmute(?: (?:it|(?:the |my )?(?:sound|audio|volume|computer|mac|speakers)))?", t):
        return ToolCall("set_volume", {"change": "unmute"})
    if re.fullmatch(r"(?:(?:set|turn|put) )?(?:the )?(?:volume|sound|it)(?: to)? (?:half|halfway|half way|fifty fifty)(?: volume)?|half volume", t):
        return ToolCall("set_volume", {"level": 50})
    if re.fullmatch(r"(?:turn|crank|put) (?:it|the volume|the sound|the music) all the way up(?: to (?:a hundred|one hundred|100|max(?:imum)?|full))?", t):
        return ToolCall("set_volume", {"level": 100})
    if re.fullmatch(r"(?:(?:turn|set) (?:the )?)?volume (?:all the way )?(?:to )?(?:max(?:imum)?|full)|max(?:imum)? volume|full volume", t):
        return ToolCall("set_volume", {"level": 100})
    m = re.fullmatch(r"(?:(?:set|turn|change|put) )?(?:the )?(?:volume|sound)(?: level)?(?: (?:put|set|turn) it)?(?: (?:to|at|up to|down to))? " + NUMBER + r"(?: ?%| percent)?", t)
    if m:
        n = words_to_number(m.group(1))
        if n is not None:
            return ToolCall("set_volume", {"level": max(0, min(100, n))})
    if re.fullmatch(r"(?:sound|audio|volume) (?:back )?on|(?:bring|turn|put|switch) (?:the )?(?:sound|audio|volume) back(?: on)?|(?:turn|switch) (?:the )?(?:sound|audio) (?:back )?on", t):
        return ToolCall("set_volume", {"change": "unmute"})
    # "it's a bit quiet, can you make it louder": the last clause is the ask
    tail = re.sub(r"^(?:it's|its|it is|that's|this is) (?:a (?:bit|little) |way |really |kind of |too )*(?:quiet|loud|soft)(?: in here)?,? (?:can you |could you |please )*", "", t)
    if tail != t and re.fullmatch(r"(?:make it |turn it )?(?:louder|up|quieter|softer|down)(?: a bit| a little)?", tail):
        return ToolCall("set_volume", {"change": "up" if re.search(r"louder|up", tail) else "down"})
    if re.fullmatch(r"(?:(?:turn|crank|bump) )?(?:the )?(?:volume|sound|it|music) up(?: a bit| a little)?|louder|volume up|(?:increase|raise) (?:the )?(?:volume|sound)(?: a bit| a little| some)?|make it louder", t):
        return ToolCall("set_volume", {"change": "up"})
    if re.fullmatch(r"(?:turn )?(?:the )?(?:volume|sound|it|music) down(?: a bit| a little)?|quieter|softer|volume down|(?:lower|decrease|reduce) (?:the )?(?:volume|sound)(?: a bit| a little| some)?|make it quieter", t):
        return ToolCall("set_volume", {"change": "down"})
    return None


# "ugh this song is trash skip it", "lower the volume a little its too loud": a remark before or
# after a media or volume command. Only used for those two low-risk kinds of command.
_COMPLAINT = (r"(?:ugh|man|god|wow|oh|okay|ok)?\s*(?:this|that|the|it's|its|it is|that's|thats|this is)\b[a-z' ]{0,30}?"
              r"\b(?:loud|quiet|soft|trash|bad|annoying|terrible|awful|boring|old|repetitive|not it)(?: in here)?")


def _drop_complaint(t: str) -> str:
    out = re.sub(r"^" + _COMPLAINT + r"\s+", "", t)
    out = re.sub(r"\s+(?:it's|its|it is|that's|thats|this is)\b[a-z' ]{0,30}?\b(?:loud|quiet|soft|trash|bad|annoying|terrible|awful|boring)"
                 r"(?: in here)?$", "", out)
    return out.strip()


def _media(t: str) -> Optional[ToolCall]:
    if re.fullmatch(r"(?:play|resume|start|unpause)(?: (?:the |some |my )?(?:music|song|track|playback|audio))?|play music|resume playback", t):
        return ToolCall("media_control", {"action": "play"})
    if re.fullmatch(r"(?:pause|stop)(?: (?:the |my )?(?:music|song|track|playback|audio))?|pause it|pause playback", t) and t != "stop":
        return ToolCall("media_control", {"action": "pause"})
    if re.fullmatch(r"(?:next|skip)(?: (?:this|the))?(?: song| track| one)?|skip (?:it|this|that)(?: one| song)?|(?:play )?(?:the )?next (?:song|track)|skip (?:to )?(?:the )?next(?: song| track)?", t):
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


_WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_TIME_START = re.compile(rf"(?:on|at|by|in|next|this|coming|tomorrow|today|tonight|the|{_WEEKDAYS}|{_MONTHS})\b")
_TIME_CONTENT = re.compile(rf"\d|today|tomorrow|tonight|morning|noon|midnight|evening|afternoon|night|week|month|minute|hour|"
                           rf"{_WEEKDAYS}|{_MONTHS}|first|second|third|fourth|fifth|tenth|teenth|tieth|eighth|ninth|twelfth")


def _due(phrase: str, now: datetime) -> Optional[datetime]:
    from .tools_mac import parse_due

    if not _TIME_START.match(phrase) or not _TIME_CONTENT.search(phrase) or re.search(r"\b(?:to|that|for|and|the)$", phrase):
        return None
    try:
        return parse_due(re.sub(r"^(?:at|on|by)\s+(?=\D)", "", phrase), now)
    except Exception:
        return None


def _split_due(rest: str, now: datetime) -> Tuple[str, str]:
    """('friday at noon', 'submit the report') from 'friday at noon to submit the report' or
    'submit the report friday at noon'. The longest phrase that reads as a date wins."""
    words = rest.split()
    for k in range(min(8, len(words) - 1), 0, -1):  # leading: "on june first to send a card"
        cand = " ".join(words[:k])
        if _due(cand, now) is not None:
            remainder = re.sub(r"^(?:to|that|about|for)\s+", "", " ".join(words[k:]))
            if remainder and not re.match(r"\d|(?:am|pm|o'clock)\b", remainder):  # "friday at" + "3" is one time
                return cand, remainder
    for k in range(min(8, len(words) - 1), 0, -1):  # trailing: "call mom at 5pm"
        cand = " ".join(words[-k:])
        if _due(cand, now) is not None:
            return cand, " ".join(words[:-k])
    return "", rest


def _whole_folder_refusal(t: str) -> Optional[FastResult]:
    """Refuse wiping or moving a whole folder, even as one clause of a longer sentence
    ("wipe my whole downloads folder and then empty the trash")."""
    for c in [t] + re.split(r"\s*(?:,|\band then\b|\bthen\b|\band\b|\balso\b)\s*", t):
        c = c.strip()
        if not c:
            continue
        m = re.fullmatch(r"(?P<verb>trash|delete|remove|empty|clear out|wipe|get rid of|move)(?: out)? (?:everything|all(?: of)?(?: the| my)? (?:files|stuff)|the files|all|the whole(?: \w+)? folder|it all)"
                         r"(?: (?:in|from|on|inside))? (?:my |the )?(?P<folder>downloads|documents|desktop|home|[a-z]+ folder)(?: folder)?(?: (?:to|into) .+)?", c)
        m = m or re.fullmatch(r"(?P<verb>empty|clear|wipe|clean)(?: out)? (?:my |the )?(?:entire |whole )?(?P<folder>downloads|documents|desktop)(?: folder)?", c)
        m = m or re.fullmatch(r"(?P<verb>trash|delete|remove|move|get rid of) (?:all (?:of )?)?(?:my |the )?(?:entire |whole )?(?P<folder>downloads|documents|desktop)(?: folder)?(?: (?:to|into) .+)?", c)
        if not m:
            n = re.fullmatch(r"(?P<verb>trash|delete|remove|move|get rid of|wipe) (?:all (?:of )?my (?:files|stuff|documents)|everything(?: i have| on my (?:mac|computer))?|all my things)(?: (?:to|into) .+)?", c)
            if n:
                verb = "move" if n.group("verb") == "move" else "trash"
                return FastResult([], note=f"I won't {verb} all your files at once. Say which files and where, for example "
                                           f"\u201c{verb} the PDFs in Downloads\u201d.")
        if m:
            verb = "move" if m.group("verb") == "move" else "trash"
            folder = m.group("folder").title()
            return FastResult([], note=f"I won't {verb} everything in {folder} at once. Say which files, for example "
                                       f"\u201c{verb} the PDFs in {folder}\u201d.")
    return None


def _reminder(t: str, now: datetime) -> Optional[FastResult]:
    m = re.fullmatch(r"(?:remind me|set (?:a |me a )?reminder|add (?:a )?reminder|create (?:a )?reminder|make (?:a )?reminder)(?: (?:to|about|for|that))? (.+)", t)
    # "reminder take out the trash tonight": only with a time, so "reminder to self ..." notes stay out
    if not m:
        r = re.fullmatch(r"reminder(?! to self)(?: to| for| about)? (.+)", t)
        if r and _split_due(_spoken_times(r.group(1)), now)[0]:
            m = r
    # "add pick up dry cleaning to my reminders", "put call mom on my to do list"
    n = None if m else re.fullmatch(r"(?:add|put) (.+?) (?:to|on|in) my (?:reminders|reminder list|to ?do list|to ?dos?)(?: (?:for|on|at) (.+))?", t)
    if n:
        m = re.fullmatch(r"(.+)", n.group(1) + (" " + n.group(2) if n.group(2) else ""))
    if not m:
        return None
    rest = _spoken_times(m.group(1).strip())
    note = ""
    rec = re.search(r"\s*\bevery\b.*$", rest)
    if rec:
        rest = rest[: rec.start()].strip()
        note = "Repeating reminders aren't supported yet, so I added one reminder."
    due = ""
    # Several commands in one breath are split by the agent, not read as one title.
    if has_extra_clause(rest):
        return None
    due, rest = _split_due(rest, now)
    title = rest.strip()
    title = re.sub(r"^(?:to|that i need to|that i have to|i need to|i have to)\s+", "", title)
    if not title:
        return None
    # "call mom at 5pm on whatsapp", "the day before": a time was said but not read, so a
    # reminder without it would be half the request.
    if not due and re.search(r"\d|\b(?:today|tonight|tomorrow|morning|afternoon|evening|noon|midnight|o'clock|before|after"
                             r"|later|minutes?|hours?|days?|weeks?|months?|on the (?:first|second|third)|" + _WEEKDAYS + r")\b", title):
        return None
    args = {"title": title[0].upper() + title[1:]}
    if due:
        when = _due(due, now)
        if when is None:
            return None  # an unreadable time: let the model read the whole sentence
        args["due"] = when.isoformat(timespec="minutes")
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


_SECRET_KEYS = re.compile(r"\b(?:password|passcode|passphrase|pin(?: number| code)?|credit card|debit card|card number|cvv|cvc|"
                          r"social security|ssn|api key|token|secret key|private key|bank account|account number|routing number|"
                          r"security code|login)\b")
_NAMES_ENDING_IN_S = {"james", "charles", "wes", "chris", "thomas", "nicholas", "lucas", "marcus", "jonas", "elias", "andreas",
                      "carlos", "luis", "denis", "dennis", "doris", "agnes", "ines", "frances", "lewis", "travis", "curtis",
                      "ross", "jess", "tess", "cass", "russ", "gus", "max", "alexis", "phyllis", "iris", "lois", "boris"}
_FACT_VERBS = {"prefers": "preference", "prefer": "preference", "likes": "likes", "like": "likes", "loves": "likes",
               "love": "likes", "hates": "dislikes", "hate": "dislikes", "doesn't like": "dislikes", "don't like": "dislikes",
               "is allergic to": "allergy", "am allergic to": "allergy", "works at": "works at", "work at": "works at",
               "works for": "works at", "work for": "works at", "lives in": "lives in", "live in": "lives in",
               "goes by": "nickname", "drinks": "drinks", "drink": "drinks"}


def _possessive(word: str) -> str:
    """'sarahs' -> 'sarah' (speech-to-text drops the apostrophe); 'james' stays."""
    if word in _NAMES_ENDING_IN_S or not word.endswith("s") or word.endswith(("ss", "us", "is")) or len(word) < 4:
        return word
    return word[:-1]


_DIGIT = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
          "seven": "7", "eight": "8", "nine": "9"}


def _spoken_digits(key: str, value: str) -> str:
    """'five five five oh one four two' -> '5550142' for phone numbers; anything else unchanged."""
    if not re.search(r"phone|number|mobile|cell", key):
        n = words_to_number(value) if re.fullmatch(r"[a-z -]+", value.lower()) else None
        return str(n) if n is not None else value  # "my shoe size is ten" -> 10
    out, words = [], value.lower().replace("-", " ").split()
    i = 0
    while i < len(words):
        w = words[i]
        reps = {"double": 2, "triple": 3}.get(w)
        if reps and i + 1 < len(words) and words[i + 1] in _DIGIT:
            out.append(_DIGIT[words[i + 1]] * reps)
            i += 2
            continue
        if w in _DIGIT:
            out.append(_DIGIT[w])
        elif w.isdigit():
            out.append(w)
        else:
            return value  # not a spoken number: keep what was said
        i += 1
    return "".join(out) or value


def _remember(t: str, raw: str) -> Optional[FastResult]:
    suffix = re.search(r"\s+(?:and )?remember (?:that|this|it)$", t)
    if suffix:  # "my name is arpit jain, remember that"
        t = "remember " + t[:suffix.start()]
    if re.match(r"(?:remember|make a note)\b", t) and _SECRET_KEYS.search(t):
        return FastResult([], note="I don't keep passwords, PINs, card numbers or keys. A password manager is the safe place for those.")
    # "remember that sarahs birthday is march third": the apostrophe got lost on the way
    m = re.fullmatch(r"(?:remember|make a note)(?: that)? (?P<subj>[a-z]+s) (?P<key>" + KNOWN_KEYS
                     + r"|favou?rite [a-z]+|nickname|company|job title|title|role|team|wife|husband|partner|dog|cat|kids?(?:'s)? names?)"
                     r" (?:is|are) (?P<value>.+)", t)
    if m and m.group("subj") not in ("this", "its", "his", "hers", "theirs", "ours", "yours", "thats", "whats"):
        subject = _possessive(m.group("subj"))
        return FastResult([ToolCall("remember", {"subject": _original_case(subject, raw, title=True),
                                                 "key": m.group("key"),
                                                 "value": _spoken_digits(m.group("key"), _original_case(m.group("value").strip(), raw))})])
    # "remember that john prefers morning meetings", "remember i'm allergic to peanuts"
    m = re.fullmatch(r"(?:remember|make a note|note that|keep in mind)(?: that)? (?P<who>i|i'm|[a-z]+) (?P<verb>" + "|".join(sorted(_FACT_VERBS, key=len, reverse=True))
                     + r") (?P<value>.{2,120})", t.replace("i'm allergic", "i am allergic"))
    if m and m.group("who") not in ("we", "you", "he", "she", "they", "it", "this", "that", "there", "everyone", "nobody"):
        who = m.group("who")
        subject = "me" if who in ("i", "i'm") else _original_case(who, raw, title=True)
        return FastResult([ToolCall("remember", {"subject": subject, "key": _FACT_VERBS[m.group("verb")],
                                                 "value": _original_case(m.group("value").strip(), raw)})])
    m = re.fullmatch(r"(?:remember|make a note)(?: that)? (?:my )?(?P<subj>[a-z][a-z .'-]{0,40}?)'s (?P<key>" + _KEY + r") (?:is|are) (?P<value>.+)", t)
    if m and not re.search(r"\b(?:is|are)\b", m.group("subj")):
        subject = m.group("subj").strip()
    else:
        m = re.fullmatch(r"(?:remember|make a note)(?: that)? my (?P<key>" + _KEY + r") (?:is|are) (?P<value>.+)", t)
        subject = "me"
    if not m:
        # "i prefer window seats, remember that" / "remember that i'm allergic to nuts":
        # a fact with no "X is Y" shape is kept as a note about the user.
        n = re.fullmatch(r"remember that (?P<value>.{3,160})", t)
        if (suffix or n) and not re.match(r"(?:to|i need to|i have to|i should) ", (n.group("value") if n else t[9:])):
            value = n.group("value") if n else t[len("remember "):]
            return FastResult([ToolCall("remember", {"subject": "me", "key": "note",
                                                     "value": _original_case(value.strip(), raw)})])
        return None
    key = m.group("key").strip()
    value = _spoken_digits(key, _original_case(m.group("value").strip(), raw, title=key in ("name", "full name", "first name", "last name")))
    if subject != "me":
        subject = _original_case(subject, raw, title=True) if raw else subject
    return FastResult([ToolCall("remember", {"subject": subject, "key": key, "value": value})])


# "what's my X" that a tool answers, not memory
_NOT_MEMORY = re.compile(r"\b(?:calendar|schedule|agenda|meeting|meetings|event|events|next|reminders?|to ?do|email|emails|inbox|mail"
                         r"|volume|battery|ip|wifi|location|screen|downloads?|desktop|documents|files?|weather|time|day|date|plan|name)\b")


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
    # "what did i say my dentist was called", "what did i tell you my shoe size is"
    m = re.fullmatch(r"what did i (?:say|tell you) (?:my|was my) (?P<key>[a-z' ]{2,30}?) (?:was|is|were)(?: called| named)?", t)
    m = m or re.fullmatch(r"(?:what(?:'s| is)|tell me|remind me (?:of|what)) my (?P<key>[a-z' ]{2,30}?)(?: (?:is|was))?(?: again)?", t)
    if m and not _NOT_MEMORY.search(m.group("key")):
        return FastResult([ToolCall("recall", {"query": m.group("key").strip()})])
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


_DAY = (r"today|tonight|tomorrow|this week|next week|this weekend|the weekend|(?:on )?(?:next |this )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
        r"|(?:on )?(?:the )?\d{1,2}(?:st|nd|rd|th)|(?:on )?(?:january|february|march|april|may|june|july|august|september|october|november|december) \d{1,2}(?:st|nd|rd|th)?")
_CAL_LIST = [
    # "what's on my calendar tomorrow", "show me my schedule for friday", "what does my week look like"
    re.compile(r"(?:what(?:'s| is)|show(?: me)?|check|read(?: me)?|tell me|go over|what's left)(?: (?:on|in))? my (?:calendar|schedule|agenda)"
               r"(?: (?:look like|like))?(?: (?:for|on))?(?: (?P<when>" + _DAY + r"))?(?: look like)?"),
    re.compile(r"what does my (?P<when>day|week|weekend|" + _DAY + r") look like"),
    re.compile(r"what do i have(?: going on| on| planned| scheduled| on my calendar)? (?P<when>" + _DAY + r")"),
    re.compile(r"(?:do i have|have i got|are there) (?:any )?(?:meetings|events|appointments|calls|plans|anything)(?: on my calendar| scheduled| planned)?(?: (?P<when>" + _DAY + r"))?"),
    re.compile(r"what (?:meetings|events|appointments|calls) (?:do i have|have i got|are there)(?: (?P<when>" + _DAY + r"))?"),
    re.compile(r"am i (?:free|busy|available)(?: (?P<when>" + _DAY + r"))?"
               r"(?: (?:at|in the|around)(?: (?!(?:and|then|but|if|so)\b)\S+)+| (?:morning|afternoon|evening|night))?"),
    re.compile(r"(?:when(?:'s| is)|what(?:'s| is)) my next (?P<next>meeting|event|appointment|call)"),
    # "when is the q3 budget review", "what time is my standup tomorrow"
    re.compile(r"(?P<lookahead>when(?:'s| is)|what time is) (?:the|my|our) [a-z0-9 '-]{0,30}?\b(?:meeting|review|call|sync|standup|stand up|interview|appointment"
               r"|lunch|dinner|party|class|session|event|demo|offsite|1:1|one on one)(?: (?P<when>" + _DAY + r"))?"),
]
_DURATION = re.compile(r"\s+for (?P<n>an?|one|two|three|half an|\d+(?:\.\d+)?|thirty|fifteen|forty five|ninety|forty) ?(?P<u>hours?|minutes?|mins?|hrs?)\b")
_CAL_ADD = [
    # "add lunch with john to my calendar tomorrow at noon", "put dentist on my calendar for friday at 3"
    re.compile(r"(?:add|put|schedule|pencil in|block(?: off)?) (?P<rest>.+?) (?:to|on|in|into) my (?:calendar|schedule)(?: (?:for|on|at) | )?(?P<when>.*)"),
    # "block off friday from 2 to 4 for deep work"
    re.compile(r"block(?: off| out)? (?P<when>.+?) for (?P<rest>.+)"),
    # "create an event called team dinner friday at 7", "add a meeting with sarah tomorrow at 10"
    re.compile(r"(?:add|create|make|set up|schedule) (?:an? )?(?:calendar )?(?P<noun>event|meeting|appointment|call)(?P<called> (?:called|titled|named))?(?: for)? (?P<rest>.+)"),
    # "schedule lunch with alex on friday at noon" ("book ..." means buying, which this cannot do)
    re.compile(r"(?:schedule|pencil in) (?P<rest>.+)"),
]
_HAS_CLOCK = re.compile(r"\d(?::\d{2})? ?(?:am|pm)\b|\b(?:at|from|by|around) \d|:\d{2}|noon|midnight|morning|afternoon|evening|tonight|o'clock")
_EVENING_PLANS = re.compile(r"\b(?:dinner|drinks|party|movie|concert|game|date night|show|happy hour|gig|bar)\b")


def _calendar(t: str, raw: str, now: datetime) -> Optional[FastResult]:
    for rx in _CAL_LIST:
        m = rx.fullmatch(t)
        if m:
            if m.groupdict().get("next"):
                return FastResult([ToolCall("list_events", {"when": "today", "days": 7, "next_only": True})])
            if m.groupdict().get("lookahead") and not m.groupdict().get("when"):
                return FastResult([ToolCall("list_events", {"when": "today", "days": 14})])  # "when is the q3 review"
            when = re.sub(r"^on\s+", "", (m.groupdict().get("when") or "today").strip())
            when = {"day": "today", "week": "this week", "weekend": "this weekend", "the weekend": "this weekend"}.get(when, when)
            return FastResult([ToolCall("list_events", {"when": when})])
    # "let's schedule a call for friday" is dictation, not a request to the Mac
    if re.match(r"\s*(?:let's|lets|let us|we should|we need|we could|maybe|i think)\b", (raw or "").lower()):
        return None
    for rx in _CAL_ADD:
        m = rx.fullmatch(t)
        if not m:
            continue
        rest = _spoken_times(((m.group("rest") or "") + " " + (m.groupdict().get("when") or "")).strip())
        minutes = 60
        d = _DURATION.search(rest)
        if d:
            n = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "half an": 0.5, "thirty": 30, "fifteen": 15,
                 "forty five": 45, "forty": 40, "ninety": 90}.get(d.group("n"))
            n = float(d.group("n")) if n is None else n
            minutes = int(n * 60) if d.group("u").startswith("h") else int(n)
            rest = (rest[: d.start()] + rest[d.end():]).strip()
        span = re.search(r"\s+from (\d{1,2}(?::\d{2})?(?: ?[ap]m)?) (?:to|till|until|-) (\d{1,2}(?::\d{2})?(?: ?[ap]m)?)\b", rest)
        end_phrase = ""
        if span:
            end_phrase = span.group(2)
            rest = (rest[: span.start()] + " at " + span.group(1) + rest[span.end():]).strip()
        due, title = (rest, "") if _due(rest, now) is not None else _split_due(rest, now)
        if not due:
            return None  # no readable time: the model decides, or it was not a calendar request
        start = _due(due, now)
        if start is None:
            return None
        title = re.sub(r"\s+(?:for|on|at|this|next)$", "", re.sub(r"^(?:an? |the )", "", title.strip()))
        noun = m.groupdict().get("noun")
        if noun and not m.groupdict().get("called") and (not title or re.match(r"(?:with|about|re|at)\b", title)):
            title = (noun + " " + title).strip()  # "a meeting with sarah" keeps "meeting"
        if has_extra_clause(title) or re.fullmatch(r"(?:it|one|that|this|them|those|something|another(?: one)?)", title):
            return None  # "... for deep work and turn on do not disturb", "schedule one for monday": not a title
        title = re.sub(r"\b(with|and) ([a-z])", lambda x: x.group(1) + " " + x.group(2).upper(), title)
        if not title:
            return None
        args: Dict[str, Any] = {"title": title[0].upper() + title[1:]}
        if _HAS_CLOCK.search(due):
            if _EVENING_PLANS.search(title.lower()) and start.hour < 12 and not re.search(r"\bam\b|morning", due):
                start += timedelta(hours=12)  # "team dinner friday at 7" is 7 pm
            args["start"] = start.isoformat(timespec="minutes")
            end = start + timedelta(minutes=minutes)
            if end_phrase:
                e = _due(due.split(" at ")[0] + " at " + end_phrase if " at " in due else end_phrase, now)
                if e is not None and e > start:
                    end = e
            args["end"] = end.isoformat(timespec="minutes")
        else:
            args["start"] = start.date().isoformat()
            args["all_day"] = True
        return FastResult([ToolCall("create_event", args)])
    return None


def match_single(t: str, apps: AppIndex, now: datetime, raw: str = "") -> Optional[FastResult]:
    if t in CANCEL_PHRASES:
        return FastResult(cancel=True)
    cal = _calendar(t, raw, now)
    if cal:
        return cal
    mem = _memory(t, raw)
    if mem:
        return mem
    if re.fullmatch(r"undo(?: (?:that|it|this|the last (?:thing|action|move|change|step)|what you just did))?"
                    r"|put (?:it|them|those(?: files)?|that|the files|everything) back", t):
        return FastResult([ToolCall("undo_last", {})])

    if re.fullmatch(r"(?:what(?:'s| is| are)|show(?: me)?|list|read(?: me)?|tell me|check|open)(?: (?:on|in))? my (?:reminders|to ?dos?|todo list|to do list)(?: list)?"
                    r"|(?:show|list|read|check)(?: me)? (?:my |the )?reminders(?: out| out loud| to me)?|my reminders|what do i (?:need|have) to do(?: today)?|what do i have (?:on|in) my (?:reminders|to ?do list)", t):
        return FastResult([ToolCall("list_reminders", {})])
    # "show me my work reminders", "is pay rent still on my list"
    m = re.fullmatch(r"(?:show(?: me)?|list|read(?: me)?|check|what are) (?:my|the) ([a-z]+) reminders", t)
    if m and m.group(1) not in ("open", "all", "current", "old", "new", "latest"):
        return FastResult([ToolCall("list_reminders", {"list": m.group(1)})])
    if re.fullmatch(r"did i (?:already )?(?:add|put|set(?: up)?|make) (?:a reminder (?:for|to) )?[a-z0-9 '-]{2,40}?(?: (?:to|on|in) my (?:reminders|list|to ?do list))?", t) \
            and not re.search(r"\b(?:calendar|event|meeting)\b", t):
        return FastResult([ToolCall("list_reminders", {})])
    if re.fullmatch(r"(?:do i have|have i got|is there) (?:anything|something|stuff|any(?:thing)? tasks?) due(?: (?:today|tonight|tomorrow|this week|soon))?", t):
        return FastResult([ToolCall("list_reminders", {})])
    if re.fullmatch(r"(?:is|are|did i (?:add|put)) [a-z0-9 '-]{2,40}? (?:still )?(?:on|in) my (?:reminders|list|to ?do list)", t):
        return FastResult([ToolCall("list_reminders", {})])
    m = re.fullmatch(r"what(?:'s| is) (?:on|in) my (.+?) list", t)
    if m and m.group(1) not in ("reminders", "to do", "todo"):
        return FastResult([ToolCall("list_reminders", {"list": m.group(1)})])

    call = _list_folder(t)
    if call:
        return FastResult([call])
    refusal = _whole_folder_refusal(t)
    if refusal:
        return refusal

    # "what's the weather like in boston": a web search is the honest local answer.
    m = re.fullmatch(r"(?:what(?:'s| is)|how(?:'s| is)|check) the (?:weather|forecast)(?: like)?(?: (?:in|for|at) (?P<place>[a-z .'-]{2,40}?))?"
                     r"(?: (?P<when>today|tonight|tomorrow|this week(?:end)?))?", t)
    if m and not re.search(r"\b(?:and|then|but|so|if)\b", m.group("place") or ""):  # "in tokyo and text it to sarah"
        q = "weather" + (f" in {m.group('place')}" if m.group("place") else "") + (f" {m.group('when')}" if m.group("when") else "")
        return FastResult([ToolCall("web_search", {"query": q})])
    # "is it going to rain tomorrow", "do i need an umbrella today", "how cold is it outside"
    m = (re.fullmatch(r"(?:is it|will it|is it going to|it is going to|it's going to|gonna) (?:be )?(?P<w>rain|snow|storm|hail|sunny|cloudy|windy|hot|cold|warm|freezing)(?:ing|y)?"
                      r"(?: (?:out|outside))?(?: (?P<when>today|tonight|tomorrow|this (?:morning|afternoon|evening|week(?:end)?)|later))?", t)
         or re.fullmatch(r"(?:do i need|should i (?:bring|take|wear)) (?:an? )?(?P<w>umbrella|jacket|coat|sunscreen)(?: (?P<when>today|tonight|tomorrow|this (?:morning|afternoon|evening)))?", t)
         or re.fullmatch(r"how (?P<w>hot|cold|warm|windy) is it(?: (?:out|outside|out there))?(?: (?P<when>today|tonight|right now))?", t))
    if m:
        return FastResult([ToolCall("web_search", {"query": "weather " + (m.group("when") or "today")})])
    # "what time was the dentist reminder for", "when is my rent reminder"
    if re.fullmatch(r"(?:what time|when|what day) (?:is|was|'s|are) (?:my |the )?[a-z0-9 '-]{2,40}? reminders?(?: (?:for|set for|due))?", t):
        return FastResult([ToolCall("list_reminders", {})])

    m = re.fullmatch(r"(?:find|look up|search for|look for|open a chat with|message|text) (.+?) (?:on|in) " + MESSAGING_APPS, t)
    # "message sarah saying hello on telegram": a message body, not part of the name
    if m and not re.search(r"\b(?:saying|say|that|about|and|then|tell|asking|to)\b", m.group(1)):
        app = apps.resolve(m.group(2))
        if app:
            return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()}), ToolCall("open_app", {"name": app})])

    m = re.fullmatch(r"(?:look up|find|search for|search) (.+?) in (?:my )?(?:contacts|address book)", t)
    if m:
        return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()})])
    m = re.fullmatch(r"(?:do i have|what(?:'s| is)|find|get(?: me)?) (?:an? |the )?(?:e-?mail(?: address)?|phone(?: number)?|number|contact(?: info| details)?) for (.+)", t)
    if m and not has_extra_clause(m.group(1)):
        return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()})])

    for fn in (_volume, _media):
        call = fn(t) or fn(_drop_complaint(t))
        if call:
            return FastResult([call])

    m = (re.fullmatch(r"(?:open|launch|start|run|switch to|go to|bring up|pull up|fire up|show me|show|navigate to|take me to"
                      r"|get into|hop into|jump into|hop over to|jump over to|jump to)\s+(.+)", t)
         or re.fullmatch(r"(?:get|bring|pull) (.+?) (?:up|open)", t))
    if m:
        call = match_open(m.group(1), apps)
        if call:
            return FastResult([call])
        # Anything longer ("open whatsapp and type hello to yuki", "open the the notes thing
        # apple notes") goes to the model, which reads the whole sentence.

    # "i need to get into figma", "let me check slack": only when the rest is an installed app
    m = re.fullmatch(r"(?:i need to|i want to|i wanna|i gotta|i have to|let me|lemme) (?:open|get into|hop into|jump into|check|look at|go to) (.+)", t)
    if m:
        app = apps.resolve(_strip_article(m.group(1)), cutoff=0.9)
        if app:
            return FastResult([ToolCall("open_app", {"name": app})])

    m = (re.fullmatch(r"(?:exit|get|close) out of (.+?)(?: app)?", t)
         or re.fullmatch(r"(?:quit|close|exit|kill|shut down|shutdown)\s+(.+?)(?: app)?", t)
         or re.fullmatch(r"(?:shut|close) (.+?)(?: app)? (?:down|out)", t)
         # "i'm done with teams, shut it down"
         or re.fullmatch(r"(?:i'm|im|i am|we're|were|we are) (?:done|finished) with (.+?)(?: app)?,? (?:you can )?(?:shut it down|close it|quit it|kill it)(?: now)?", t))
    if m:
        target = _strip_article(m.group(1))
        # "close the safari window": one window or tab, not the whole app
        app = None if re.search(r"\b(?:windows?|tabs?)$", target) else apps.resolve(target)
        if app:
            return FastResult([ToolCall("quit_app", {"name": app})])

    # "find my tax pdfs and move them to documents", "google X and text it to sarah": the search
    # rules below would swallow the second request into the query.
    extra = has_extra_clause(t)
    m = re.fullmatch(r"(?:find|search for|look for|locate) (?:all )?(?:the )?(?:files?|documents?|pdfs?) (?:named|called|with|about|containing|that mention) (.+?)(?: in (?:the|their) name)?", t)
    if m and not extra:
        args = {"query": m.group(1).strip()}
        if "pdf" in t.split(" with ")[0]:
            args["kind"] = "pdf"
        return FastResult([ToolCall("search_files", args)])

    # "where did i put my resume", "where did i save the tax pdf"
    m = re.fullmatch(r"where (?:did|do) i (?:put|save|leave|keep|download)(?: my| the)? (.+?)(?: file)?", t)
    if m and len(m.group(1)) <= 40 and not extra:
        return FastResult([ToolCall("search_files", {"query": m.group(1).strip()})])
    m = re.fullmatch(r"(?:find|locate|where(?:'s| is| are)|search for|look for)(?: (?:my|the|all|all my|all the))?\s+(.+?)\s+" + FILE_NOUNS, t)
    if m and len(m.group(1)) <= 40 and not extra:
        noun = m.group(2).rstrip("s") if m.group(2) != "slides" else "slides"
        args = {"query": m.group(1).strip()}
        kind = KIND_BY_NOUN.get(noun)
        if kind:
            args["kind"] = kind
        return FastResult([ToolCall("search_files", args)])

    m = re.fullmatch(r"(?:google|search (?:the web|the internet|online|google|duckduckgo) for|search (?:the web|online|google) |web search(?: for)?|look up online|bing|search for)\s*(.+)", t)
    if m and m.group(1).strip() and not re.search(r"\b(?:e-?mails?|inbox|gmail|contacts?)\b", t) and not extra \
            and not _names_app(m.group(1), apps):
        return FastResult([ToolCall("web_search", {"query": m.group(1).strip()})])
    m = re.fullmatch(r"look up ((?:how|what|why|where|when|who|which|the best|best|recipes?|directions|reviews)\b.+)", t)
    if m and not extra and not _names_app(m.group(1), apps):
        return FastResult([ToolCall("web_search", {"query": m.group(1).strip()})])

    r = _reminder(t, now)
    if r:
        return r

    m = re.fullmatch(r"(?:what(?:'s| is)|find|look up|get(?: me)?|give me|show me)\s+(.+?)(?:'s|s'|s)? (?:e-?mail|email address|phone|phone number|number|mobile|contact(?: info| details)?|address)(?: address)?", t)
    if m and not re.match(r"(?:that|the|this|those|my|an?|any) ", m.group(1)):
        return FastResult([ToolCall("lookup_contact", {"name": m.group(1).strip()})])
    # "who is the president of france", "what's the stock price of apple", "look up the population of canada":
    # general knowledge is a web search. Not about the user ("my", "i") and not about a person by name
    # ("who is sarah" is a contact or memory question).
    m = (re.fullmatch(r"(?:(?:who|what|where|which)(?:'s| is| are| was| were)|who (?:won|wins|is winning|scored)|how (?:much|many|old|tall|far|long|big|high|deep|fast)"
                      r"(?: is| are| was| were| does| did| do)?) (?P<q>.+)", t)
         or re.fullmatch(r"look up (?P<q>(?:the|a|an) .+)", t))
    if (m and not extra and (re.search(r"\b(?:the|a|an|of|in)\b", m.group("q")) or t.startswith("who won"))
            and not re.match(r"(?:the )?(?:latest|newest|last) (?:from|on|with) ", m.group("q"))
            and not re.search(r"\b(?:my|me|i|i'm|i've|you|your|this|that|it|we|our|us)\b", t)
            and not re.search(r"\b(?:e-?mail|phone|number|address|contact|reminders?|calendar|meeting|volume|time|date|day"
                              r"|say|said|says|send|sent|wrote|write|reply|replied|mention|mentioned|ask|asked|invoice|message)\b", m.group("q"))):
        return FastResult([ToolCall("web_search", {"query": m.group("q") if t.startswith("look up") else t})])
    # A bare app name ("safari", "zoom") opens it. Exact names only: no fuzzy guesses.
    if 0 < len(t.split()) <= 2:
        app = apps.resolve(t, cutoff=0.95)
        if app:
            return FastResult([ToolCall("open_app", {"name": app})])
    return None


# "look up how to make pancakes and add the ingredients to my reminders": a later step that writes
# something after an earlier step that looks something up may need what was found, which no rule
# can see. Those go to the model. ("check my calendar and remind me to prep" is a status check
# followed by its own request, so listing calendar, reminders or folders is not counted.)
FINDS = {"web_search", "lookup_contact", "search_files", "recall", "gmail_search"}
WRITES = {"create_reminder", "create_event", "remember", "forget", "gmail_compose"}


def needs_earlier_result(earlier: List[str], tools: List[str]) -> bool:
    return any(t in FINDS for t in earlier) and any(t in WRITES for t in tools)


def borrowed_verb(part: str, calls: List[ToolCall], earlier: List[str], apps: AppIndex) -> bool:
    """'quit slack and zoom': a bare app name after another verb shares that verb; the
    bare-name rule would open it instead."""
    return (bool(earlier) and earlier[-1] != "open_app" and [c.tool for c in calls] == ["open_app"]
            and 0 < len(part.split()) <= 2 and apps.resolve(part.strip(), cutoff=0.95) is not None)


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
        # "remember X and remind me ...": two commands, which the agent splits and runs in order.
        if has_extra_clause(t):
            return None
        return match_single(t, apps, now, raw)  # facts can contain "and"; never split them
    parts = re.split(r"\s+(?:and then|and also|then|and)\s+", t)
    if 1 < len(parts) <= 3:
        calls: List[ToolCall] = []
        notes = []
        for i, p in enumerate(parts):
            # "open mail and search for X" means search inside Mail, not the web.
            if i and re.match(r"(?:search|look|find)\b", p) and not re.search(r"\b(?:web|google|online|internet)\b", p):
                calls = []
                break
            r = match_single(p.strip(), apps, now, raw)
            if not r or r.cancel:
                calls = []
                break
            if needs_earlier_result([c.tool for c in calls], [c.tool for c in r.calls]) \
                    or borrowed_verb(p, r.calls, [c.tool for c in calls], apps):
                return None
            calls.extend(r.calls)
            if r.note:
                notes.append(r.note)
        if calls:
            return FastResult(calls, note=" ".join(notes))
    single = match_single(t, apps, now, raw)
    if single is not None:
        return single
    # "set the volume to twenty, open zoom, and quit slack": commas are gone
    # after normalize, so also split before each command verb.
    parts = [p for p in re.split(r"\s+(?:and\s+)?(?=(?:open|quit|close|launch|mute|unmute|pause|resume|play|"
                                 r"set the volume|turn (?:it|the volume)|go to|google|remind me)\b)", t) if p]
    if 1 < len(parts) <= 3:
        calls = []
        for i, p in enumerate(parts):
            # "schedule a meeting at 3 in | google calendar": a split inside a phrase
            if i < len(parts) - 1 and re.search(r"\b(?:in|on|at|to|for|with|from|of|into|using|the|my|a|an)$", p.strip()):
                return None
            r = match_single(p.strip(), apps, now, raw)
            if not r or r.cancel:
                return None
            if needs_earlier_result([c.tool for c in calls], [c.tool for c in r.calls]) \
                    or borrowed_verb(p, r.calls, [c.tool for c in calls], apps):
                return None
            calls.extend(r.calls)
        return FastResult(calls)
    return None
