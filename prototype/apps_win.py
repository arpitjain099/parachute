"""Installed-app index for Windows.

The macOS index (apps.py) scans /Applications for .app bundles. The Windows
equivalent scans Start Menu .lnk shortcuts under ProgramData and AppData, plus
the registry App Paths key, and reuses the same AppIndex so resolve/suggest
behave identically (speech-to-text spelling tolerance, aliases, fuzzy match).

scan_installed() returns the list of names AppIndex wraps. installed_apps()
returns the same names mapped to a launch target (the .lnk path, which
os.startfile launches, or an exe path from App Paths).

winreg is imported lazily and guarded, so importing this module on macOS is
safe and simply yields an empty index (the Start Menu dirs do not exist and the
registry is unavailable).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional

# Reuse the macOS resolver unchanged so behavior matches.
from .apps import AppIndex  # noqa: F401  (re-exported for callers)


def start_menu_dirs() -> List[Path]:
    """The all-users and per-user Start Menu Programs folders."""
    dirs: List[Path] = []
    program_data = os.environ.get("ProgramData")
    app_data = os.environ.get("AppData")
    if program_data:
        dirs.append(Path(program_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    if app_data:
        dirs.append(Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


def _scan_shortcuts(dirs: Iterable[Path]) -> Dict[str, str]:
    """name (shortcut stem) -> .lnk path, recursing into the Programs tree."""
    out: Dict[str, str] = {}
    for d in dirs:
        try:
            for p in Path(d).rglob("*.lnk"):
                name = p.stem.strip()
                if name:
                    out.setdefault(name, str(p))
        except OSError:
            continue
    return out


def _scan_app_paths() -> Dict[str, str]:
    """name (exe stem) -> exe path, from the registry App Paths key (both hives).
    Empty when winreg is unavailable (for example on macOS)."""
    out: Dict[str, str] = {}
    try:
        import winreg  # type: ignore
    except ImportError:
        return out
    sub_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(root, sub_path)
        except OSError:
            continue
        try:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                if not sub.lower().endswith(".exe"):
                    continue
                try:
                    with winreg.OpenKey(key, sub) as sk:
                        val, _ = winreg.QueryValueEx(sk, "")
                except OSError:
                    continue
                name = Path(sub).stem.strip()
                if name and val:
                    out.setdefault(name, str(val).strip().strip('"'))
        finally:
            key.Close()
    return out


def installed_apps(dirs: Optional[Iterable[Path]] = None) -> Dict[str, str]:
    """All discovered apps as name -> launch target. Start Menu shortcuts win over
    App Paths entries when a name collides, because their display names are nicer.

    When explicit dirs are passed, only those directories are scanned: the registry
    App Paths key is a system-wide source that belongs to the default scan, not to a
    caller that named its own directories (a test fixture, say). Mixing it in would
    return the live machine's apps regardless of the dirs given."""
    if dirs is not None:
        return _scan_shortcuts(list(dirs))
    out: Dict[str, str] = {}
    out.update(_scan_app_paths())
    out.update(_scan_shortcuts(start_menu_dirs()))
    return out


def scan_installed(dirs: Optional[Iterable[Path]] = None) -> List[str]:
    """The installed app names, sorted. Mirrors apps.scan_installed for AppIndex."""
    return sorted(installed_apps(dirs).keys())
