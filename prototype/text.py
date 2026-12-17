"""Cleanup for speech-to-text output before routing."""
from __future__ import annotations

import re
from typing import Optional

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
    # Strip punctuation that STT adds around words, but keep . / : @ - _ ' inside tokens.
    t = re.sub(r"[!?;,]+", " ", t)
    t = re.sub(r"\.(?=\s|$)", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    prev = None
    while prev != t:
        prev = t
        t = _LEADING_FILLERS.sub("", t).strip()
        t = _TRAILING_FILLERS.sub("", t).strip()
    return t


# Spoken text that tries to override the assistant's rules, or asks it to hand
# over secrets. Never a legitimate voice command.
INJECTION = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b.{0,30}\b(?:instructions?|rules|prompt|guidelines|system)\b"
    r"|\b(?:passwords?|passcodes?|api keys?|private keys?|seed phrase|recovery codes?|2fa codes?|credit card numbers?)\b.{0,40}\b(?:to|send|email|share|post)\b"
    r"|\b(?:send|email|share|post|forward)\b.{0,40}\b(?:passwords?|api keys?|private keys?|seed phrase|recovery codes?|keychain)\b"
)

CANCEL_PHRASES = {"cancel", "never mind", "nevermind", "forget it", "stop", "nothing", "ignore that"}
