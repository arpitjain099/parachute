"""Run AppleScript safely.

Every script is a constant file in prototype/applescript/ with an
`on run argv` handler. User and model text only ever travels as argv items, so
it reaches AppleScript as data and can never become code (AGENTS.md rule 6).

The script is passed as a program file, not with -e: osascript stops option
parsing at the program file, so an argument such as "-e" stays an argument.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional, Sequence

SCRIPT_DIR = Path(__file__).parent / "applescript"


class OsaError(RuntimeError):
    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


def run(script_name: str, args: Sequence[str] = (), timeout: float = 30) -> str:
    path = SCRIPT_DIR / f"{script_name}.applescript"
    if not path.is_file():
        raise OsaError(f"missing AppleScript {path.name}")
    argv = ["/usr/bin/osascript", str(path)] + [str(a) for a in args]
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OsaError(f"{script_name} timed out after {timeout:.0f}s")
    if res.returncode != 0:
        err = res.stderr.strip()
        code = None
        # osascript errors look like: "...: execution error: Message (-1743)"
        if err.endswith(")") and "(" in err:
            try:
                code = int(err[err.rindex("(") + 1 : -1])
            except ValueError:
                pass
        raise OsaError(explain(err, code), code)
    return res.stdout.rstrip("\n")


def explain(err: str, code: Optional[int]) -> str:
    """Turn the common osascript failures into something a user can act on."""
    if code == -1743:
        return ("macOS blocked automation. Open System Settings > Privacy & Security > "
                "Automation and allow the app running Voice Agent to control the target app.")
    if code == -128:
        return "cancelled"
    if code == -1728 or "Can’t get" in err or "Can't get" in err:
        return "not found: " + _short(err)
    if code == -600 or "isn’t running" in err:
        return "app is not running"
    if "JavaScript through AppleScript is turned off" in err or "Allow JavaScript from Apple Events" in err:
        return ("Chrome blocks page reading. In Chrome choose View > Developer > "
                "Allow JavaScript from Apple Events, then try again.")
    return _short(err) or "AppleScript failed"


def _short(err: str) -> str:
    if "execution error:" in err:
        err = err.split("execution error:", 1)[1]
    return err.strip()[:300]


def notify(message: str, title: str = "Voice Agent", subtitle: str = "") -> None:
    try:
        run("notify", [message[:400], title[:120], subtitle[:120]], timeout=5)
    except OsaError:
        pass


def lines(out: str) -> List[str]:
    return [ln for ln in out.split("\n") if ln.strip()]
