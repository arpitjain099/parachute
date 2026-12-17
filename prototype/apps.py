"""Installed-app index and name resolution, tolerant of speech-to-text
spelling ('safary', 'vs code', 'chrome')."""
from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional

APP_DIRS = [
    "/Applications",
    "/Applications/Utilities",
    "/System/Applications",
    "/System/Applications/Utilities",
    str(Path.home() / "Applications"),
    "/System/Library/CoreServices/Applications",
]

# Spoken name -> canonical app name. Only used when the canonical app exists.
ALIASES: Dict[str, List[str]] = {
    "chrome": ["Google Chrome"],
    "google chrome": ["Google Chrome"],
    "browser": ["Google Chrome", "Safari", "Arc", "Firefox"],
    "vs code": ["Visual Studio Code"],
    "vscode": ["Visual Studio Code"],
    "visual studio": ["Visual Studio Code"],
    "code": ["Visual Studio Code"],
    "teams": ["Microsoft Teams"],
    "word": ["Microsoft Word"],
    "excel": ["Microsoft Excel"],
    "powerpoint": ["Microsoft PowerPoint"],
    "outlook": ["Microsoft Outlook"],
    "settings": ["System Settings", "System Preferences"],
    "system preferences": ["System Settings", "System Preferences"],
    "preferences": ["System Settings", "System Preferences"],
    "itunes": ["Music"],
    "apple music": ["Music"],
    "imessage": ["Messages"],
    "texts": ["Messages"],
    "messages app": ["Messages"],
    "task manager": ["Activity Monitor"],
    "activity": ["Activity Monitor"],
    "app store": ["App Store"],
    "calculator app": ["Calculator"],
    "one password": ["1Password"],
    "1 password": ["1Password"],
    "facetime": ["FaceTime"],
    "face time": ["FaceTime"],
    "iterm": ["iTerm"],
    "whatsapp": ["WhatsApp"],
    "what's app": ["WhatsApp"],
}


def scan_installed(dirs: Iterable[str] = APP_DIRS) -> List[str]:
    names = set()
    for d in dirs:
        try:
            for entry in os.scandir(d):
                if entry.name.endswith(".app"):
                    names.add(entry.name[:-4])
        except OSError:
            continue
    return sorted(names)


class AppIndex:
    def __init__(self, names: Iterable[str]):
        self.names = sorted(set(names))
        self._lower = {n.lower(): n for n in self.names}

    def resolve(self, spoken: str, cutoff: float = 0.82) -> Optional[str]:
        """Best installed app for a spoken name, or None when unsure."""
        s = re.sub(r"\s+", " ", spoken.strip().lower())
        s = re.sub(r"^(?:the|my)\s+", "", s)
        s = re.sub(r"\s+(?:app|application|window)$", "", s)
        if not s:
            return None
        if s in self._lower:
            return self._lower[s]
        for cand in ALIASES.get(s, []):
            if cand.lower() in self._lower:
                return self._lower[cand.lower()]
        squashed = s.replace(" ", "")
        for low, name in self._lower.items():
            if low.replace(" ", "") == squashed:
                return name
        # Fuzzy only on names of similar length, so 'notes' never becomes 'Notion'.
        match = difflib.get_close_matches(s, list(self._lower), n=1, cutoff=cutoff)
        if match:
            return self._lower[match[0]]
        # 'slack app' style or a first word match ('microsoft word' said as 'word' handled above).
        starts = [n for low, n in self._lower.items() if low.split(" ")[0] == s and len(s) >= 4]
        if len(starts) == 1:
            return starts[0]
        return None

    def suggest(self, spoken: str) -> Optional[str]:
        match = difflib.get_close_matches(spoken.strip().lower(), list(self._lower), n=1, cutoff=0.6)
        return self._lower[match[0]] if match else None
