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
        import os
        try:
            import ctypes
            from ctypes import wintypes

            NameDisplay = 3  # EXTENDED_NAME_FORMAT.NameDisplay
            get = ctypes.windll.secur32.GetUserNameExW  # type: ignore[attr-defined]
            size = wintypes.ULONG(0)
            get(NameDisplay, None, ctypes.byref(size))  # first call sizes the buffer
            if size.value:
                buf = ctypes.create_unicode_buffer(size.value)
                if get(NameDisplay, buf, ctypes.byref(size)):
                    name = (buf.value or "").strip()
                    if name:
                        return name
        except Exception:
            pass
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

def _win_cred_target(service: str, account: str) -> str:
    """The Credential Manager target name used by the ctypes fallback. Only used
    when the `keyring` package is not importable, so it just has to be stable
    between our own read and write."""
    return f"{service}:{account}"


def _win_cred_read(target: str) -> str:
    """Read a generic credential's blob as text via advapi32.CredReadW. Returns
    "" when absent. Windows-only; callers guard on IS_WINDOWS."""
    import ctypes
    from ctypes import wintypes

    CRED_TYPE_GENERIC = 1

    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
    ptr = ctypes.POINTER(_CREDENTIAL)()
    ok = advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr))
    if not ok:
        return ""
    try:
        cred = ptr.contents
        size = int(cred.CredentialBlobSize)
        if not size:
            return ""
        raw = ctypes.string_at(cred.CredentialBlob, size)
        try:
            return raw.decode("utf-16-le")
        except UnicodeDecodeError:
            return raw.decode("utf-8", "ignore")
    finally:
        advapi32.CredFree(ptr)


def _win_cred_write(target: str, account: str, secret: str) -> bool:
    """Store a generic credential via advapi32.CredWriteW. Windows-only."""
    import ctypes
    from ctypes import wintypes

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIAL()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = account or None
    advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
    return bool(advapi32.CredWriteW(ctypes.byref(cred), 0))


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
        # Prefer the `keyring` package (its Windows backend is Credential Manager).
        try:
            import keyring

            return keyring.get_password(service, account) or ""
        except ImportError:
            pass
        except Exception:
            return ""
        # Fall back to Credential Manager directly via advapi32.
        try:
            return _win_cred_read(_win_cred_target(service, account))
        except Exception:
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
        import getpass

        # getpass reads from the console without echo; the value never travels
        # through this process's stdout or a subprocess argument.
        try:
            secret = getpass.getpass(f"Value for {service}/{account} (input hidden): ")
        except (EOFError, KeyboardInterrupt):
            return False
        if not secret:
            return False
        try:
            import keyring

            keyring.set_password(service, account, secret)
            return bool(keychain_get(service, account))
        except ImportError:
            pass
        except Exception:
            return False
        try:
            if _win_cred_write(_win_cred_target(service, account), account, secret):
                return bool(keychain_get(service, account))
        except Exception:
            return False
        return False
    _unsupported("keychain_set_prompt")
    return False


def keychain_set(service: str, account: str, secret: str) -> bool:
    """Store a secret passed directly, for the GUI key flow where the value arrives
    over the loopback HTTP API rather than an interactive prompt. Returns True if saved.

    Prefers the `keyring` package so the secret never becomes a process argument;
    falls back to the platform store. An empty account or secret is a no-op."""
    secret = (secret or "").strip()
    if not account or not secret:
        return False
    # keyring first on either platform (Keychain on macOS, Credential Manager on Windows):
    # no value on the command line, so it never shows up in a process list.
    try:
        import keyring

        keyring.set_password(service, account, secret)
        if keychain_get(service, account) == secret:
            return True
    except ImportError:
        pass
    except Exception:
        pass
    if IS_MAC:
        # Fallback: the security CLI takes the value as an argument (a brief ps exposure).
        # Acceptable here because the call is local and single user, and keyring above
        # avoids it whenever that package is installed.
        try:
            res = subprocess.run(
                ["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", secret],
                capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return res.returncode == 0 and keychain_get(service, account) == secret
    if IS_WINDOWS:
        try:
            if _win_cred_write(_win_cred_target(service, account), account, secret):
                return keychain_get(service, account) == secret
        except Exception:
            return False
        return False
    _unsupported("keychain_set")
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
        text = f"{subtitle}\n{message}" if subtitle else message
        # Try win10toast first, then WinRT, then PowerShell BurntToast. Any failure
        # is swallowed: a missed notification must never break a command.
        try:
            from win10toast import ToastNotifier  # type: ignore

            ToastNotifier().show_toast(title, text, duration=5, threaded=True)
            return
        except Exception:
            pass
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Import-Module BurntToast -ErrorAction Stop; "
                 f"New-BurntToastNotification -Text {_ps_quote(title)}, {_ps_quote(text)}"],
                capture_output=True, timeout=10,
            )
        except Exception:
            pass
        return
    return


def _ps_quote(s: str) -> str:
    """Single-quote a string for PowerShell so it is passed as literal data."""
    return "'" + str(s).replace("'", "''") + "'"


# --- the hands (control layer) ------------------------------------------

def build_hands(cfg: Dict[str, Any], asker: Any) -> Any:
    """Construct the platform's Hands implementation (the control layer the
    agent acts through). This is the single switch the Windows port flips to
    swap mac-cua/AppleScript for UIA/PowerShell."""
    if IS_MAC:
        from .tools_mac import MacHands
        return MacHands(cfg, asker)
    if IS_WINDOWS:
        from .tools_win import WinHands
        return WinHands(cfg, asker)
    _unsupported("build_hands")
