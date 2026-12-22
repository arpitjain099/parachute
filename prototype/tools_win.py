"""Real Windows hands. Mirrors MacHands (tools_mac.py) method for method so the
agent's tool specs bind unchanged, using only what ships with Windows plus a few
optional packages, and degrading to a clear ToolError where a macOS-only service
(Apple Reminders, Calendar, Contacts) has no cheap Windows equivalent yet.

Design rules kept here:
- Every subprocess gets an argument list, never a shell string.
- File actions stay inside the home folder and refuse whole profile folders.
- "Trash" means the Windows Recycle Bin, so undo can put files back.
- All Windows-only modules (ctypes, winreg, keyring, pycaw, send2trash, winshell,
  win32com, win10toast) are imported lazily inside methods and wrapped in
  try/except so this module imports cleanly on macOS (where the suite runs).

Optional Windows pip dependencies (all optional; each has a built-in fallback or
a graceful ToolError when missing):
- keyring        secrets in Credential Manager (platform_api falls back to ctypes)
- send2trash     move files to the Recycle Bin (fallback: SHFileOperation via ctypes)
- winshell + pywin32 (win32com)  restore from the Recycle Bin on undo, read Explorer
                 selection (fallback: a clear message pointing at the Recycle Bin)
- pycaw + comtypes  system volume (fallback: ToolError "not available on Windows yet")
- win10toast     toast notifications (handled in platform_api; fallback: PowerShell)

See docs/windows/python-setup.md for install and calibration notes.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, quote_plus, urlparse

from . import platform_api, ui_control
from .apps import AppIndex
from .apps_win import installed_apps
from .config import STATE_DIR
from .memory import MemoryStore, MemoryToolsMixin
from .tool_specs import register
from .tools import Asker, ToolError, expand_path
# Reuse the platform-neutral helpers from the macOS hands rather than duplicating them.
from .tools_mac import (
    ActionLog,
    SKIP_PARTS,
    kind_matches,
    kind_of,
    normalize_url,
    summarize_windows,
    unique_destination,
)

NOT_YET = "{} is not available on Windows yet"

# Top-level user-profile folders we refuse to move or trash wholesale, the Windows
# analog of the macOS Documents/Desktop/... guard.
WIN_PROFILE_FOLDERS = {
    "Documents", "Desktop", "Downloads", "Pictures", "Music", "Videos", "Movies",
    "Favorites", "Links", "Contacts", "Saved Games", "Searches", "OneDrive", "Public",
}
# Folders to skip while walking the home tree for a file search.
WIN_SKIP = set(SKIP_PARTS) | {"AppData", "Application Data", "$Recycle.Bin"}

# Virtual-key codes for the media keys (used by media_control via keybd_event).
_VK_MEDIA = {
    "play": 0xB3, "pause": 0xB3, "toggle": 0xB3,  # VK_MEDIA_PLAY_PAUSE (a toggle)
    "next": 0xB0,       # VK_MEDIA_NEXT_TRACK
    "previous": 0xB1,   # VK_MEDIA_PREV_TRACK
}
_VK_VOLUME_MUTE = 0xAD


class WinHands(MemoryToolsMixin):
    def __init__(self, cfg: Dict[str, Any], asker: Asker, home: Optional[Path] = None,
                 log: Optional[ActionLog] = None, memory: Optional[MemoryStore] = None):
        self.cfg = cfg
        self.memory = memory or MemoryStore(cfg=cfg)
        self.asker = asker
        self.home = home or Path.home()
        self.log = log or ActionLog()
        self._apps: Optional[AppIndex] = None
        self._apps_at = 0.0
        self._targets: Dict[str, str] = {}
        # Any app, through the UIA tree (va-uia.exe), when it is installed.
        bridge = ui_control.find_mac_cua(cfg)
        self.ui_bridge = ui_control.UiBridge(bridge) if bridge else None
        self.ui_tools = ui_control.UI_TOOLS if bridge else set()
        if bridge:
            register(ui_control.UI_SPECS, untrusted=ui_control.UI_READ)

    # ---------------------------------------------------------------- any app

    def ui(self, tool: str, args: Dict[str, Any]) -> str:
        assert self.ui_bridge is not None
        out = self.ui_bridge.call(tool, args)
        return f"<data>\n{out}\n</data>" if tool in ui_control.UI_READ else (out or "Done.")

    def ui_risk(self, tool: str, args: Dict[str, Any]) -> str:
        return ui_control.risk(tool, args, self.ui_bridge.last_state if self.ui_bridge else {})

    def ui_describe(self, tool: str, args: Dict[str, Any]) -> str:
        """The confirmation text. Read the app again now and show where a send really
        goes; a send into the wrong conversation is refused here."""
        assert self.ui_bridge is not None
        summary = ui_control.describe(tool, args, self.ui_bridge.last_state)
        fresh = self.ui_bridge.call("get_app_state", {"app": args.get("app")}) if args.get("app") else ""
        convo = ui_control.check_recipient(tool, args, fresh)
        where = f"Open conversation: {convo}" if convo else "I can't tell which conversation is open. Check the app before you allow this."
        return f"{summary}\n{where}" + (f"\nFor: {args['to']}" if args.get("to") else "")

    # ---------------------------------------------------------------- helpers

    @property
    def apps(self) -> AppIndex:
        if self._apps is None or time.time() - self._apps_at > 300:
            self._targets = installed_apps()
            self._apps = AppIndex(self._targets.keys())
            self._apps_at = time.time()
        return self._apps

    def app_names(self) -> List[str]:
        return self.apps.names

    def frontmost_app(self) -> str:
        """The foreground window's app, via GetForegroundWindow + the window title.
        Best effort; "" when it cannot be read."""
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return ""
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            name = _process_name(pid.value)
            if name:
                return Path(name).stem
            length = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            return (buf.value or "").strip()
        except Exception:
            return ""

    def _resolve_app(self, name: str) -> str:
        app = self.apps.resolve(name)
        if app:
            return app
        hint = self.apps.suggest(name)
        raise ToolError(f"'{name}' isn't installed" + (f". Did you mean {hint}?" if hint else "."))

    def _safe_file(self, p: str, must_exist: bool = True) -> Path:
        path = expand_path(p, self.home)
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        home = self.home.resolve()
        if must_exist and not path.exists():
            raise ToolError(f"{p} doesn't exist")
        if home not in resolved.parents:
            raise ToolError(f"{p} is outside your home folder; I only move or trash files inside it")
        rel = resolved.relative_to(home)
        if rel.parts and rel.parts[0] in ("AppData", "Application Data"):
            raise ToolError("I don't touch files in your AppData folder")
        if len(rel.parts) == 1 and rel.parts[0] in WIN_PROFILE_FOLDERS:
            raise ToolError(f"refusing to act on your whole {rel.parts[0]} folder")
        return path

    # ---------------------------------------------------------------- apps

    def open_app(self, name: str) -> str:
        app = self._resolve_app(name)
        target = self._targets.get(app, app)
        try:
            os.startfile(target)  # type: ignore[attr-defined]
        except OSError as e:
            raise ToolError(getattr(e, "strerror", None) or f"couldn't open {app}")
        self._recent_app = (app, time.time())
        return f"Opened {app}"

    def quit_app(self, name: str) -> str:
        app = self._resolve_app(name)
        image = _exe_name_for(self._targets.get(app, ""))
        if not image:
            raise ToolError(f"I can't tell which process {app} is, so I won't force it to quit. Close it from its window.")
        import subprocess

        # taskkill without /F sends a close request to GUI windows (a graceful quit).
        res = subprocess.run(["taskkill", "/IM", image], capture_output=True, text=True, timeout=20)
        if res.returncode == 0:
            return f"Quit {app}"
        if "not found" in (res.stdout + res.stderr).lower() or res.returncode == 128:
            return f"{app} wasn't running"
        raise ToolError((res.stderr or res.stdout).strip() or f"couldn't quit {app}")

    # ---------------------------------------------------------------- web

    def open_url(self, url: str, browser: str = "") -> str:
        u = normalize_url(url)
        platform_api.open_url(u)
        return f"Opened {urlparse(u).hostname}"

    def web_search(self, query: str, browser: str = "", open_top: bool = False) -> str:
        base = self.cfg.get("search_url", "https://www.google.com/search?q=")
        platform_api.open_url(base + quote_plus(query))
        return (f"Opened Google results for {query}; the top hit is what you want"
                if open_top else f"Searched the web for {query}")

    # ---------------------------------------------------------------- sound

    def set_volume(self, level: Optional[int] = None, change: Optional[str] = None) -> str:
        try:
            from ctypes import POINTER, cast  # noqa: F401

            from comtypes import CLSCTX_ALL  # type: ignore
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore
        except ImportError:
            raise ToolError(NOT_YET.format("Setting the volume") + " (install pycaw)")
        try:
            devices = AudioUtilities.GetSpeakers()
            iface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            vol = cast(iface, POINTER(IAudioEndpointVolume))
            if level is not None:
                pct = max(0, min(100, int(level)))
                vol.SetMute(0, None)
                vol.SetMasterVolumeLevelScalar(pct / 100.0, None)
                return f"Volume {pct}"
            move = (change or "up").lower()
            if move == "mute":
                new_mute = 0 if vol.GetMute() else 1
                vol.SetMute(new_mute, None)
                return "Muted" if new_mute else f"Volume {round(vol.GetMasterVolumeLevelScalar() * 100)}"
            cur = vol.GetMasterVolumeLevelScalar()
            step = 0.1 if move == "up" else -0.1
            new = max(0.0, min(1.0, cur + step))
            vol.SetMute(0, None)
            vol.SetMasterVolumeLevelScalar(new, None)
            return f"Volume {round(new * 100)}"
        except Exception as e:
            raise ToolError(f"couldn't change the volume: {e}")

    def media_control(self, action: str) -> str:
        vk = _VK_MEDIA.get(action)
        if vk is None:
            raise ToolError(f"unknown media action '{action}'")
        try:
            import ctypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            KEYEVENTF_KEYUP = 0x0002
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        except Exception as e:
            raise ToolError(f"couldn't send the media key: {e}")
        verb = {"play": "Playing", "pause": "Paused", "toggle": "Toggled",
                "next": "Next track", "previous": "Previous track"}[action]
        return f"{verb} (sent to the active media app)"

    # ---------------------------------------------------------------- files

    def search_files(self, query: str, kind: str = "any") -> Dict[str, Any]:
        q = query.strip()
        if not q:
            raise ToolError("empty search")
        needle = q.lower()
        home = self.home
        hits: List[Path] = []
        for root, dirs, files in os.walk(home):
            dirs[:] = [d for d in dirs if d not in WIN_SKIP and not d.startswith(".")]
            for fname in files:
                if fname.startswith("."):
                    continue
                if needle in fname.lower():
                    p = Path(root) / fname
                    k = kind_of(p)
                    if kind not in ("any", None) and not kind_matches(kind, k):
                        continue
                    hits.append(p)
                    if len(hits) >= 200:
                        break
            if len(hits) >= 200:
                break

        def mtime(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0

        hits.sort(key=lambda p: -mtime(p))
        home_str = str(home)
        return {
            "query": q,
            "count": len(hits),
            "files": [
                {"path": str(p).replace(home_str, "~", 1), "kind": kind_of(p),
                 "modified": datetime.fromtimestamp(mtime(p)).strftime("%Y-%m-%d") if mtime(p) else ""}
                for p in hits[:15]
            ],
        }

    def list_windows(self) -> Dict[str, Any]:
        """Every visible top-level window, grouped by app. Read only."""
        rows = _enumerate_windows()
        if rows is None:
            raise ToolError(NOT_YET.format("Listing open windows"))
        return summarize_windows(rows)

    def finder_selection(self) -> Dict[str, Any]:
        """What is selected in the front File Explorer window, for "email this to john".
        Best effort via the shell; an empty result otherwise."""
        try:
            files = _explorer_selection()
        except Exception:
            files = None
        if files is None:
            return {"count": 0, "files": [],
                    "note": NOT_YET.format("Reading the File Explorer selection")}
        out = []
        for line in files:
            p = Path(line)
            if not p.exists():
                continue
            out.append({"path": str(p).rstrip("\\/").replace(str(self.home), "~", 1), "kind": kind_of(p)})
        return {"count": len(out), "files": out[:20]}

    def list_folder(self, path: str, older_than_days: Optional[int] = None, sort: str = "newest") -> Dict[str, Any]:
        folder = expand_path(path, self.home)
        if not folder.is_dir():
            raise ToolError(f"{path} is not a folder")
        now = time.time()
        items = []
        by_kind: Dict[str, int] = {}
        try:
            entries = list(os.scandir(folder))
        except PermissionError:
            raise ToolError(f"Windows blocked reading {folder}. Check the folder's permissions and try again.")
        for e in entries:
            if e.name.startswith("."):
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            age = int((now - st.st_mtime) // 86400)
            if older_than_days is not None and age < older_than_days:
                continue
            p = Path(e.path)
            k = kind_of(p)
            by_kind[k] = by_kind.get(k, 0) + 1
            items.append({"path": str(p).replace(str(self.home), "~", 1), "kind": k,
                          "size_mb": round(st.st_size / 1e6, 1) if e.is_file() else None, "age_days": age})
        items.sort(key=lambda x: x["age_days"], reverse=(sort == "oldest"))
        return {"folder": str(folder).replace(str(self.home), "~", 1), "count": len(items), "by_kind": by_kind,
                "items": items[:60], "truncated": len(items) > 60}

    def open_file(self, path: str) -> str:
        p = expand_path(path, self.home)
        if not p.exists():
            raise ToolError(f"{path} doesn't exist")
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
        except OSError as e:
            raise ToolError(getattr(e, "strerror", None) or f"couldn't open {path}")
        return f"Opened {p.name or p}"

    def move_files(self, paths: List[str], destination: str) -> Dict[str, Any]:
        import shutil

        if len(paths) > 500:
            raise ToolError("too many files in one step (limit 500)")
        sources = [self._safe_file(p) for p in paths]
        dest = destination.strip()
        low = dest.lower()
        if dest.startswith(("/", "~")) or re.match(r"^[a-z]:[\\/]", low) or low.split("/")[0].split("\\")[0] in (
                "downloads", "documents", "desktop", "pictures", "movies", "videos", "music folder"):
            dest_dir = expand_path(dest, self.home)
        else:
            dest_dir = sources[0].parent / dest
        self._safe_file(str(dest_dir / "x"), must_exist=False)  # destination must be inside home too
        dest_dir.mkdir(parents=True, exist_ok=True)
        pairs = []
        for src in sources:
            if src.parent.resolve() == dest_dir.resolve():
                continue  # already there
            if src.is_dir() and (src.resolve() == dest_dir.resolve() or src.resolve() in dest_dir.resolve().parents):
                raise ToolError(f"can't move {src.name} into itself")
            target = unique_destination(dest_dir, src.name)
            shutil.move(str(src), str(target))
            pairs.append([str(src), str(target)])
        if pairs:
            self.log.append({"op": "move", "pairs": pairs, "created_dir": str(dest_dir)})
        return {"moved": len(pairs), "destination": str(dest_dir).replace(str(self.home), "~", 1)}

    def trash_files(self, paths: List[str]) -> Dict[str, Any]:
        if len(paths) > 500:
            raise ToolError("too many files in one step (limit 500)")
        sources = [self._safe_file(p) for p in paths]
        _to_recycle_bin([str(p) for p in sources])
        # dst is the original path: undo_last restores it from the Recycle Bin by that path.
        pairs = [[str(s), str(s)] for s in sources]
        self.log.append({"op": "trash", "pairs": pairs})
        return {"trashed": len(pairs), "note": "Moved to the Recycle Bin. Say 'undo' to put them back."}

    def undo_last(self) -> str:
        import shutil

        entry = self.log.last_open()
        if not entry:
            raise ToolError("nothing to undo")
        if entry["op"] == "trash":
            return self._undo_trash(entry)
        restored, problems = 0, []
        for src, dst in reversed(entry["pairs"]):
            original, current = Path(src), Path(dst)
            if not current.exists():
                problems.append(f"{current.name} is gone")
                continue
            if original.exists():
                problems.append(f"{original} already exists")
                continue
            try:
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(current), str(original))
                restored += 1
            except OSError as e:
                problems.append(f"{current.name}: {e.strerror}")
        self.log.mark_undone(entry["ts"])
        created = Path(entry.get("created_dir", ""))
        try:
            if created.is_dir() and not any(created.iterdir()):
                created.rmdir()
        except OSError:
            pass
        msg = f"Restored {restored} item(s)"
        if problems:
            msg += ". Could not restore: " + "; ".join(problems[:5])
        return msg

    def _undo_trash(self, entry: Dict[str, Any]) -> str:
        originals = [Path(src) for src, _ in entry["pairs"]]
        restored, problems = _restore_from_recycle_bin([str(p) for p in originals])
        self.log.mark_undone(entry["ts"])
        if restored is None:
            raise ToolError("The files are in the Recycle Bin. Open it and use Restore to put them back; "
                            "automatic undo of a Recycle Bin delete needs the pywin32 and winshell packages.")
        msg = f"Restored {restored} item(s)"
        if problems:
            msg += ". Could not restore: " + "; ".join(problems[:5]) + ". Use Restore in the Recycle Bin for those."
        return msg

    # ---------------------------------------------------------------- people

    def lookup_contact(self, name: str) -> Dict[str, Any]:
        remembered = self.memory_contact(name)  # what the user told us
        if remembered is not None:
            return remembered
        raise ToolError(NOT_YET.format("Looking up contacts") + ". Tell me the address and I will remember it.")

    # ---------------------------------------------------------------- gmail

    def gmail_search(self, query: str) -> Dict[str, Any]:
        url = "https://mail.google.com/mail/u/0/#search/" + quote(query, safe="")
        platform_api.open_url(url)
        return {"query": query, "results": [],
                "note": "Opened the Gmail search in your browser. Reading the results back is "
                        + NOT_YET.format("reading Gmail results").lower() + "."}

    def gmail_compose(self, to: str, subject: str = "", body: str = "", attachments: Optional[List[str]] = None) -> str:
        body = body[:1800]
        url = ("https://mail.google.com/mail/?view=cm&fs=1&to=" + quote(to, safe="@,")
               + "&su=" + quote(subject, safe="") + "&body=" + quote(body, safe=""))
        who = to or "(no recipient)"
        files = [self._attachment_file(a) for a in attachments or []]
        platform_api.open_url(url)
        if not files:
            return f"Draft to {who} is open. Review it and press Send."
        # Attaching into the browser draft is not automated on Windows yet; reveal the
        # files so the user can drag them in.
        for f in files:
            _reveal_in_explorer(f)
        names = ", ".join(f.name for f in files)
        return (f"Draft to {who} is open. Attaching files automatically is "
                + NOT_YET.format("automatic attachments").lower()
                + f", so I opened {names} in File Explorer: drag them into the draft, then press Send.")

    def _attachment_file(self, p: str) -> Path:
        from .tools import MAX_ATTACHMENT_MB, attachment_problem

        path = expand_path(p, self.home)
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ToolError(f"{p} doesn't exist")
        why = attachment_problem(str(resolved).replace(str(self.home.resolve()), "~", 1))
        if why:
            raise ToolError(f"I won't attach that: {why}")
        if not resolved.is_file():
            raise ToolError(f"{resolved.name} is a folder; zip it first or name a file")
        size = resolved.stat().st_size
        if size > MAX_ATTACHMENT_MB * 1e6:
            raise ToolError(f"{resolved.name} is {size / 1e6:.0f} MB; I attach files up to {MAX_ATTACHMENT_MB} MB")
        return resolved

    # ---------------------------------------------------------------- reminders / calendar (Apple-only)

    def create_reminder(self, title: str, due: str = "", list: str = "") -> str:  # noqa: A002
        raise ToolError(NOT_YET.format("Reminders"))

    def list_events(self, when: str = "today", days: int = 1, next_only: bool = False) -> Dict[str, Any]:
        raise ToolError(NOT_YET.format("Calendar"))

    def create_event(self, title: str, start: str, end: str = "", all_day: bool = False, calendar: str = "") -> str:
        raise ToolError(NOT_YET.format("Calendar"))

    def list_reminders(self, list: str = "") -> Dict[str, Any]:  # noqa: A002
        raise ToolError(NOT_YET.format("Reminders"))


# ---------------------------------------------------------------- module helpers


def _exe_name_for(target: str) -> str:
    """The .exe image name for taskkill, from a launch target. For a .lnk this needs
    the shortcut's target, read via win32com when present; returns "" if unknown."""
    if not target:
        return ""
    t = target.strip().strip('"')
    if t.lower().endswith(".exe"):
        return Path(t).name
    if t.lower().endswith(".lnk"):
        try:
            import win32com.client  # type: ignore

            shell = win32com.client.Dispatch("WScript.Shell")
            tp = shell.CreateShortcut(t).Targetpath
            if tp and tp.lower().endswith(".exe"):
                return Path(tp).name
        except Exception:
            return ""
    return ""


def _process_name(pid: int) -> str:
    """Full image path of a process id, or "" (via QueryFullProcessImageNameW)."""
    if not pid:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value or ""
            return ""
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return ""


def _enumerate_windows() -> Optional[List[Dict[str, Any]]]:
    """Visible top-level windows with a title, as rows for summarize_windows.
    None when the enumeration cannot run (not on Windows / ctypes failure)."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        rows: List[Dict[str, Any]] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if not length:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = (buf.value or "").strip()
            if not title:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc = Path(_process_name(pid.value)).stem
            rows.append({"app": proc or title, "process": proc, "title": title, "on_screen": True})
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return rows
    except Exception:
        return None


def _to_recycle_bin(paths: List[str]) -> None:
    """Send files to the Recycle Bin. Prefers send2trash, then winshell, then
    SHFileOperationW via ctypes. Raises ToolError if none can do it."""
    if not paths:
        return
    try:
        from send2trash import send2trash  # type: ignore

        send2trash(paths if len(paths) > 1 else paths[0])
        return
    except ImportError:
        pass
    except Exception as e:
        raise ToolError(f"couldn't move files to the Recycle Bin: {e}")
    try:
        import winshell  # type: ignore

        winshell.delete_file(paths, no_confirm=True, allow_undo=True, silent=True)
        return
    except ImportError:
        pass
    except Exception as e:
        raise ToolError(f"couldn't move files to the Recycle Bin: {e}")
    if not _sh_file_delete(paths):
        raise ToolError("couldn't move files to the Recycle Bin (install send2trash)")


def _sh_file_delete(paths: List[str]) -> bool:
    """Recycle-bin delete via SHFileOperationW with FOF_ALLOWUNDO."""
    try:
        import ctypes
        from ctypes import wintypes

        FO_DELETE = 0x0003
        FOF_ALLOWUNDO = 0x0040
        FOF_NOCONFIRMATION = 0x0010
        FOF_SILENT = 0x0004

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_uint16),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        # pFrom is a double-null-terminated list of absolute paths.
        joined = "\0".join(str(Path(p).resolve()) for p in paths) + "\0\0"
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = joined
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
        return res == 0 and not op.fAnyOperationsAborted
    except Exception:
        return False


def _restore_from_recycle_bin(originals: List[str]):
    """Restore files whose original paths are given, via the shell Recycle Bin.
    Returns (restored_count, problems). restored_count is None when no restore
    mechanism is available (so the caller can tell the user to use the Recycle Bin)."""
    try:
        import win32com.client  # type: ignore
    except ImportError:
        return None, []
    try:
        want = {str(Path(p)).lower() for p in originals}
        shell = win32com.client.Dispatch("Shell.Application")
        recycle = shell.Namespace(10)  # ssfBITBUCKET
        items = recycle.Items()
        restored, problems = 0, []
        # Iterate a snapshot: restoring removes items from the collection.
        snapshot = [items.Item(i) for i in range(items.Count)]
        for item in snapshot:
            try:
                origin = recycle.GetDetailsOf(item, 1)  # original location (folder)
                full = str(Path(origin) / item.Name).lower() if origin else item.Path.lower()
            except Exception:
                full = ""
            if full and full in want:
                try:
                    _invoke_verb(item, ("RESTORE", "Restore", "&Restore", "Undelete"))
                    restored += 1
                except Exception:
                    problems.append(item.Name)
        return restored, problems
    except Exception:
        return None, []


def _invoke_verb(item, names) -> None:
    verbs = item.Verbs()
    for i in range(verbs.Count):
        v = verbs.Item(i)
        name = (v.Name or "").replace("&", "")
        if any(name.lower() == n.replace("&", "").lower() for n in names):
            v.DoIt()
            return
    raise RuntimeError("no restore verb")


def _explorer_selection() -> Optional[List[str]]:
    """Paths selected in the front File Explorer window, via Shell.Application.
    None when the shell COM bridge is unavailable."""
    try:
        import win32com.client  # type: ignore
        import win32gui  # type: ignore
    except ImportError:
        return None
    try:
        fg = win32gui.GetForegroundWindow()
        shell = win32com.client.Dispatch("Shell.Application")
        windows = shell.Windows()
        for i in range(windows.Count):
            w = windows.Item(i)
            if w is None:
                continue
            try:
                if int(w.HWND) != int(fg):
                    continue
            except Exception:
                continue
            sel = w.Document.SelectedItems()
            return [sel.Item(j).Path for j in range(sel.Count)]
        return []
    except Exception:
        return None


def _reveal_in_explorer(path: Path) -> None:
    import subprocess

    try:
        subprocess.run(["explorer", f"/select,{path}"], timeout=10)
    except Exception:
        pass
