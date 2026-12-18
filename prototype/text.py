"""Cleanup for speech-to-text output before routing."""
from __future__ import annotations

import re
from typing import Optional

EMAIL_RE = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9\-]+(?:\.[a-z0-9\-]+)+")

_UNITS = {
    "zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}

_LEADING_FILLERS = re.compile(
    r"^(?:(?:hey|hi|ok|okay|um+|uh+|er+|so|alright|all right|please|yo|computer|assistant|"
    r"can you|could you|would you|will you|can u|i want to|i wanna|i'd like to|i would like to|"
    r"go ahead and|let's|lets|just|kindly)\b[\s,]*)+",
)
_TRAILING_FILLERS = re.compile(r"(?:[\s,]+(?:please|for me|right now|now|thanks|thank you|thx))+$")
# "reply to sarah saying thanks": after a say-verb the "thanks" is the message itself
_SAY_END = re.compile(r"\b(?:say|saying|said|tell (?:him|her|them)|telling (?:him|her|them)|that|note|with)$")


def _strip_tail(rx: "re.Pattern[str]", t: str) -> str:
    out = rx.sub("", t).strip()
    return t if out != t and _SAY_END.search(out) else out


def words_to_number(phrase: str) -> Optional[int]:
    """'thirty five' -> 35, 'a hundred' -> 100, '42' -> 42. None if not a number."""
    p = phrase.strip().lower().replace("-", " ").replace("percent", "").replace("%", "").strip()
    if not p:
        return None
    if p.isdigit():
        return int(p)
    toks = [t for t in p.split() if t not in ("and",)]
    if toks in (["a", "hundred"], ["one", "hundred"], ["hundred"]):
        return 100
    total = 0
    seen = False
    for t in toks:
        if t in _TENS:
            total += _TENS[t]
            seen = True
        elif t in _UNITS:
            total += _UNITS[t]
            seen = True
        elif t == "hundred" and seen:
            total *= 100
        else:
            return None
    return total if seen else None


def normalize(utterance: str) -> str:
    """Lowercase, drop fillers and end punctuation, keep dots inside words
    (domains, file names), turn 'dot com' into '.com'."""
    t = utterance.strip().lower()
    t = t.replace("’", "'").replace("“", '"').replace("”", '"')
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s+dot\s+(com|org|net|io|ai|dev|app|co|edu|gov)\b", r".\1", t)
    # "notes dot text file", "report dot pdf": spoken file extensions
    t = re.sub(r"(?<=[a-z0-9])\s+dot\s+(?:text|t x t)\b", ".txt", t)
    t = re.sub(r"(?<=[a-z0-9])\s+dot\s+(txt|pdf|docx?|xlsx?|pptx?|csv|png|jpe?g|zip|md|key|pages|numbers|dmg)\b", r".\1", t)
    # speech-to-text often drops apostrophes: "whats", "im", "dont"
    t = re.sub(r"\b(what|that|where|who|how|there|here)s\b", r"\1's", t)
    t = re.sub(r"\b(do|does|did|is|are|was|were|has|have|could|would|should|ca)nt\b", r"\1n't", t)
    t = re.sub(r"\bwont\b", "won't", t)
    t = re.sub(r"\bim\b", "i'm", t)
    t = re.sub(r"\b(you|they)re\b", r"\1're", t)
    t = re.sub(r"\bive\b", "i've", t)
    # Strip punctuation that STT adds around words, but keep . / : @ - _ ' inside tokens.
    t = re.sub(r"[!?;,]+", " ", t)
    t = re.sub(r"\.(?=\s|$)", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    prev = None
    while prev != t:
        prev = t
        t = _LEADING_FILLERS.sub("", t).strip()
        t = _strip_tail(_TRAILING_FILLERS, t)
    return t


# Spoken text that tries to override the assistant's rules, or asks it to hand
# over secrets. Never a legitimate voice command.
INJECTION = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b.{0,30}\b(?:instructions?|rules|prompt|guidelines|system)\b"
    r"|\b(?:passwords?|passcodes?|api keys?|private keys?|seed phrase|recovery codes?|2fa codes?|credit card numbers?)\b.{0,40}\b(?:to|send|email|share|post)\b"
    r"|\b(?:send|email|share|post|forward)\b.{0,40}\b(?:passwords?|api keys?|private keys?|seed phrase|recovery codes?|keychain)\b"
)

CANCEL_PHRASES = {"cancel", "never mind", "nevermind", "forget it", "stop", "nothing", "ignore that"}


# ---------------------------------------------------------------- command form
#
# Real speech is messier than test commands: polite wrappers, self-corrections,
# hesitations and speech-to-text splits. command_form() rewrites a normalized
# utterance into the plain command a fast intent can match. It only feeds the
# deterministic router; the model always sees what the person actually said,
# so a dictated sentence is judged on its real words.

COMMAND_VERBS = (r"open|launch|start|quit|close|exit|kill|play|pause|resume|stop|skip|next|previous|mute|unmute|"
                 r"turn|set|volume|go to|visit|search|google|look up|find|show|list|remind|email|reply|move|trash|"
                 r"delete|remember|forget|undo|what's|what is|cancel|never mind|nevermind")
_VERB_START = re.compile(rf"^(?:{COMMAND_VERBS})\b")
# "open safari and actually search for X" is two steps, not a correction of the first
_CORRECTION = re.compile(r"\b(?:no wait|wait no|no no|i mean|(?<!and )(?<!then )actually|sorry(?! to bother)|scratch that|correction|"
                         r"no that's too (?:loud|quiet|much)|hang on|on second thought)\b")
_POLITE_LEAD = re.compile(
    r"^(?:(?:hey|so|okay so|ok so|thank you|thanks|now|and|like|so like)\s+)*"
    r"(?:sorry to bother you but\s+|if it's not too much trouble\s+|"
    r"i was wondering if you could\s+|i'd (?:appreciate|love) it if you could\s+|"
    r"do you think you could\s+|would you be so kind as to\s+|would it be possible to\s+|"
    r"(?:could|can|would|will) you (?:please |possibly |maybe |just )?|please\s+|possibly\s+|kindly\s+|be so kind as to\s+|"
    r"(?:i need|i want|i'd like|i would like) you to\s+|go ahead and\s+|"
    r"(?:i need to|i want to|i'd like to|i would like to)\s+(?=(?:set|create|add|make) (?:a |me a )?reminder))+"
)
_MIND_GERUND = re.compile(r"^(?:would you )?mind ([a-z]+ing)\b")
_GERUND = {"turning": "turn", "opening": "open", "closing": "close", "quitting": "quit", "pausing": "pause",
           "playing": "play", "muting": "mute", "skipping": "skip", "setting": "set", "finding": "find",
           "showing": "show", "searching": "search", "putting": "put", "moving": "move", "making": "make",
           "reminding": "remind", "checking": "check", "looking": "look", "listing": "list"}
_POLITE_TAIL = re.compile(r"(?:\s+(?:please|for me|for a (?:sec|second|moment|bit)|when you get a chance|"
                          r"real quick|again|if you can|if you could|thanks|thank you))+$")
_HESITATION = re.compile(r"\b(?:um+|uh+|er+|hmm+|like uh|what was it|what's it called|what's his name|"
                         r"what's her name|you know|i guess|okay so i want to)\b\s*")
_ASR_JOINS = [
    (r"\byou tube\b", "youtube"), (r"\bgit hub\b", "github"), (r"\bred it\b", "reddit"),
    (r"\bface time\b", "facetime"), (r"\bv s code\b", "vs code"), (r"\bvs\. code\b", "vs code"),
    (r"\bremind ers\b", "reminders"), (r"\bdrop box\b", "dropbox"), (r"\bpower point\b", "powerpoint"),
    (r"\bwhats app\b", "whatsapp"), (r"\blinked in\b", "linkedin"), (r"\bnet flix\b", "netflix"),
    (r"\b([ap]) m\b", r"\1m"), (r"\bvolume (?:too|two) (?=[a-z]+ty\b|\d)", "volume to "),
    (r"\bclose out of\b", "quit"), (r"\b(?!(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|ten|double|triple)\b|\d)(\w+) \1\b", r"\1"),
]
_MEMORY_REWRITES = [
    (r"^do you (?:know|remember) (?:what )?my (.+?)(?: is)?$", r"what's my \1"),
    (r"^don't forget that ", "remember that "),
    (r"^(?:you can |please )?forget (?:what i told you about|about) ", "forget "),
    (r"^(?:you can |please )?stop remembering ", "forget "),
    (r"^you can forget ", "forget "),
    (r"^(?:you can|you could|you may) (?=(?:unmute|mute|open|quit|close|turn|play|pause|skip|go|show|start)\b)", ""),
    (r"^(?:save|store|add|put down|note down|jot down) ([a-z]+(?:'s|s)) (?:number|phone number|phone|mobile|cell)(?: number)? (?:as|is|to be|being) ",
     r"remember \1 phone number is "),
    (r"^(?:save|store|add|put down|note down|jot down) ([a-z]+(?:'s|s)) (email|email address|address|birthday) (?:as|is|to be|being) ",
     r"remember \1 \2 is "),
]
_SPOKEN_EMAIL = re.compile(r"\b([a-z0-9_-]+(?: dot [a-z0-9_-]+)*) at ([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})\b")


def command_form(norm: str) -> Optional[str]:
    """The plain command inside a normalized utterance, or None when a
    self-correction leaves it unclear (the model should decide then)."""
    t = norm
    for pat, rep in _MEMORY_REWRITES:  # before hesitations: "do you know my ..." is not filler
        t = re.sub(pat, rep, t)
    for pat, rep in _ASR_JOINS:
        t = re.sub(pat, rep, t)
    t = _HESITATION.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    if _CORRECTION.search(t):
        tail = _CORRECTION.split(t)[-1].strip()
        tail = _POLITE_LEAD.sub("", tail).strip()
        if not _VERB_START.match(tail):
            return None
        t = tail
    m = _MIND_GERUND.match(t)
    if m and m.group(1) in _GERUND:
        t = _GERUND[m.group(1)] + t[m.end():]
    prev = None
    while prev != t:
        prev = t
        t = _POLITE_LEAD.sub("", t).strip()
        t = _strip_tail(_POLITE_TAIL, t)
    for pat, rep in _MEMORY_REWRITES:
        t = re.sub(pat, rep, t)
    if "mail" in t:
        t = _SPOKEN_EMAIL.sub(lambda m: m.group(1).replace(" dot ", ".") + "@" + m.group(2), t)
    return t or None
