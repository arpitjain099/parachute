"""Platform seam for Parachute.

Everything OS-specific that the otherwise platform-neutral modules (config,
server, doctor, runtime) reach for goes through here, so a Windows port swaps
one file set instead of editing the agent. Today only macOS is implemented;
the Windows branches are explicit TODOs that raise or degrade, never silently
do the wrong thing.

Keep this module import-cheap and free of project imports at module load time
(import config/osa/tools_mac lazily inside functions) so it can be imported
from anywhere without cycles.
"""
from __future__ import annotations

import subprocess
import sys
from typing import Any, Dict, Optional

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform in ("win32", "cygwin")


def _unsupported(what: str) -> None:
    raise NotImplementedError(f"{what} is not implemented on this platform ({sys.platform})")


# --- identity / hardware -------------------------------------------------

def full_name() -> str:
    """The user's display name, best effort; "" if unknown."""
    if IS_MAC:
        try:
            out = subprocess.run(["id", "-F"], capture_output=True, text=True, timeout=2).stdout.strip()
            return out
        except (OSError, subprocess.SubprocessError):
            return ""
    if IS_WINDOWS:
        # TODO(windows): GetUserNameEx(NameDisplay) via ctypes; fall back to %USERNAME%.
        import os
        return os.environ.get("USERNAME", "")
    return ""


def ram_gb() -> int:
    """Total physical RAM in whole GiB, 0 if it cannot be read."""
    if IS_MAC:
        try:
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3).stdout
            return int(out.strip()) // (1024 ** 3)
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0
    if IS_WINDOWS:
        # TODO(windows): GlobalMemoryStatusEx via ctypes (ullTotalPhys).
        try:
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            ms = _MS()
            ms.dwLength = ctypes.sizeof(_MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):  # type: ignore[attr-defined]
                return int(ms.ullTotalPhys) // (1024 ** 3)
        except Exception:
            return 0
        return 0
    return 0


# --- secrets store -------------------------------------------------------

def keychain_get(service: str, account: str) -> str:
    """Read a secret from the OS secret store; "" if absent or unreadable."""
    if not account:
        return ""
    if IS_MAC:
        try:
            res = subprocess.run(
                ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return res.stdout.strip() if res.returncode == 0 else ""
    if IS_WINDOWS:
        # TODO(windows): Windows Credential Manager (DPAPI / `keyring` / cmdkey).
        return ""
    return ""


def keychain_set_prompt(service: str, account: str) -> bool:
    """Store a secret the user types at an interactive prompt, so the value never
    passes through this process. Returns True if a value was saved."""
    if IS_MAC:
        # `security ... -w` with no value prompts on the terminal.
        res = subprocess.run(["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w"])
        return res.returncode == 0 and bool(keychain_get(service, account))
    if IS_WINDOWS:
        # TODO(windows): store into Credential Manager (e.g. `keyring.set_password`).
        _unsupported("keychain_set_prompt")
    _unsupported("keychain_set_prompt")
    return False


# --- opening things ------------------------------------------------------

def open_url(url: str, timeout: float = 15) -> None:
    """Open a URL or file path in the default handler. Best effort, never raises."""
    if not url:
        return
    try:
        if IS_MAC:
            subprocess.run(["/usr/bin/open", url], capture_output=True, timeout=timeout)
        elif IS_WINDOWS:
            # TODO(windows): prefer os.startfile for local paths; `cmd /c start` for URLs.
            import os
            os.startfile(url)  # type: ignore[attr-defined]
    except Exception:
        pass


# --- notifications -------------------------------------------------------

def notify(message: str, title: str = "Parachute", subtitle: str = "") -> None:
    """Post a desktop notification. Best effort, never raises."""
    if IS_MAC:
        from . import osa
        osa.notify(message, title, subtitle)
        return
    if IS_WINDOWS:
        # TODO(windows): toast via win10toast / PowerShell BurntToast / WinRT.
        return
    return


# --- the hands (control layer) ------------------------------------------

def build_hands(cfg: Dict[str, Any], asker: Any) -> Any:
    """Construct the platform's Hands implementation (the control layer the
    agent acts through). This is the single switch the Windows port flips to
    swap mac-cua/AppleScript for UIA/PowerShell."""
    if IS_MAC:
        from .tools_mac import MacHands
        return MacHands(cfg, asker)
    if IS_WINDOWS:
        # TODO(windows): from .tools_win import WinHands; return WinHands(cfg, asker)
        _unsupported("build_hands")
    _unsupported("build_hands")
