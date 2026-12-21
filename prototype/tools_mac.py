"""Real macOS hands. Built only from what ships with macOS: open, osascript,
Spotlight (mdfind), Finder, Contacts, Reminders, and Chrome's AppleScript.

Rules kept here:
- No shell. Every subprocess gets an argument list.
- AppleScript gets user text only as argv (see osa.py).
- Files go to the Trash through Finder, never deleted. Moves never overwrite.
- File actions stay inside the home folder and refuse whole top-level folders.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, quote_plus, urlparse

from . import osa, ui_control
from .apps import AppIndex, scan_installed
from .config import STATE_DIR
from .memory import MemoryStore, MemoryToolsMixin
from .tool_specs import register
from .tools import Asker, ToolError, expand_path

GMAIL_JS = Path(__file__).parent / "skills" / "gmail_rows.js"
GMAIL_ATTACH_JS = Path(__file__).parent / "skills" / "gmail_attach.js"
GMAIL_READY_JS = ('(function(){if(location.hostname==="accounts.google.com")return "error:signed_out";'
                  'return document.querySelector(\'input[type="file"][name="Filedata"]\')?"ready":"";})();')
ATTACH_CHUNK = 900_000  # base64 characters per AppleScript call
MAX_ATTACHMENTS_TOTAL_MB = 25
CALENDAR_SRC = Path(__file__).parent / "helpers" / "calendar.swift"
CALENDAR_BUNDLED = Path(__file__).parent / "bin" / "va-calendar"


def calendar_helper() -> Path:
    """The EventKit helper: bundled in the app, or compiled once from source in a checkout."""
    if CALENDAR_BUNDLED.is_file():
        return CALENDAR_BUNDLED
    built = STATE_DIR / "bin" / "va-calendar"
    if built.is_file() and built.stat().st_mtime >= CALENDAR_SRC.stat().st_mtime:
        return built
    if not shutil.which("swiftc"):
        raise ToolError("Calendar needs the Xcode command line tools once: run xcode-select --install")
    built.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["swiftc", "-O", "-o", str(built), str(CALENDAR_SRC)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise ToolError("couldn't build the calendar helper: " + r.stderr.strip()[-300:])
    return built


def calendar_run(args: List[str], timeout: float = 100) -> str:
    try:
        r = subprocess.run([str(calendar_helper())] + args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("Calendar didn't answer. If macOS is asking for Calendar access, allow it and try again.")
    if r.returncode != 0:
        raise ToolError(r.stderr.strip() or f"calendar helper failed ({r.returncode})")
    return r.stdout


def summarize_windows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Open windows per app, from the helper's rows. No app is named in code: the model
    matches what the user said ("vs code") against these app names itself."""
    if any(r.get("title") for r in rows):
        # With titles readable, an untitled window that is not on screen is an app's hidden
        # helper window (Chrome and Handy keep one), not something the user opened.
        rows = [r for r in rows if r.get("title") or r.get("on_screen")]
    apps: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        a = apps.setdefault(r.get("app") or r.get("process") or "?", {"app": r.get("app") or r.get("process") or "?", "windows": 0, "titles": []})
        a["windows"] += 1
        if r.get("title") and len(a["titles"]) < 8:
            a["titles"].append(r["title"][:80])
    ordered = sorted(apps.values(), key=lambda a: -a["windows"])
    return {"count": len(rows), "apps": ordered}


def is_browser(app: str) -> bool:
    """True when the app says it opens web links (http in its Info.plist). Nothing is listed by name."""
    import plistlib
    from .apps import APP_DIRS
    for d in APP_DIRS:
        plist = Path(d) / f"{app}.app" / "Contents" / "Info.plist"
        if plist.exists():
            try:
                info = plistlib.loads(plist.read_bytes())
            except Exception:
                return False
            return any("http" in [s.lower() for s in t.get("CFBundleURLSchemes", [])]
                       for t in info.get("CFBundleURLTypes", []))
    return False


def upcoming(events: List[Dict[str, Any]], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Timed events that have not started yet, soonest first."""
    now = now or datetime.now()
    out = []
    for e in events:
        try:
            if not e.get("all_day") and datetime.fromisoformat(str(e.get("start"))) >= now:
                out.append(e)
        except ValueError:
            continue
    return sorted(out, key=lambda e: str(e.get("start")))


def day_range(when: str, days: int = 1, now: Optional[datetime] = None) -> "tuple[datetime, datetime]":
    """'today', 'tomorrow', 'friday', 'this week', 'next week', '2026-12-18' -> (start, end) at midnight."""
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    w = (when or "today").strip().lower()
    if w in ("this week", "the week", "week"):
        return today, today + timedelta(days=7 - today.weekday())
    if w == "next week":
        start = today + timedelta(days=7 - today.weekday())
        return start, start + timedelta(days=7)
    if w in ("this weekend", "the weekend", "weekend"):
        start = today + timedelta(days=max(0, 5 - today.weekday()))
        return start, today + timedelta(days=7 - today.weekday())
    if w in ("today", "tonight", ""):
        start = today
    else:
        d = parse_due(w, now)
        if d is None:
            raise ToolError(f"couldn't read the day '{when}'")
        start = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=max(1, min(int(days or 1), 31)))

KIND_EXT = {
    "pdf": {"pdf"},
    "image": {"png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp", "svg"},
    "video": {"mov", "mp4", "m4v", "avi", "mkv", "webm"},
    "audio": {"mp3", "m4a", "wav", "aiff", "flac", "aac"},
    "archive": {"zip", "tar", "gz", "tgz", "rar", "7z", "bz2", "xz"},
    "installer": {"dmg", "pkg", "mpkg"},
    "document": {"doc", "docx", "pages", "txt", "md", "rtf", "odt", "pdf"},
    "spreadsheet": {"xls", "xlsx", "numbers", "csv", "ods"},
    "presentation": {"ppt", "pptx", "key", "odp"},
    "code": {"py", "js", "ts", "rs", "go", "swift", "java", "c", "cpp", "h", "json", "yaml", "yml", "sh", "html", "css"},
}
SKIP_PARTS = {"Library", "node_modules", ".git", ".Trash", ".venv", "__pycache__"}


def kind_of(p: Path) -> str:
    if p.is_dir() and p.suffix != ".app":
        return "folder"
    ext = p.suffix.lower().lstrip(".")
    for kind in ("pdf", "image", "video", "audio", "archive", "installer", "spreadsheet", "presentation", "document", "code"):
        if ext in KIND_EXT[kind]:
            return kind
    if p.suffix == ".app":
        return "app"
    return "other"


def kind_matches(wanted: str, actual: str) -> bool:
    if wanted in ("any", "", None) or wanted == actual:
        return True
    return wanted == "document" and actual in ("document", "pdf", "spreadsheet", "presentation")


class ActionLog:
    """Append-only log of file actions, for undo."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path or (STATE_DIR / "actions.jsonl")

    def append(self, entry: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        entry = dict(entry, ts=time.time(), undone=False)
        with self.path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def entries(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def last_open(self) -> Optional[Dict[str, Any]]:
        for e in reversed(self.entries()):
            if not e.get("undone"):
                return e
        return None

    def mark_undone(self, ts: float) -> None:
        entries = self.entries()
        for e in entries:
            if e.get("ts") == ts:
                e["undone"] = True
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(e) + "\n" for e in entries))
        tmp.replace(self.path)


def _run(argv: List[str], timeout: float = 15) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError(f"{argv[0]} timed out")


def unique_destination(dest_dir: Path, name: str) -> Path:
    target = dest_dir / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    i = 2
    while (dest_dir / f"{stem} {i}{suffix}").exists():
        i += 1
    return dest_dir / f"{stem} {i}{suffix}"


def normalize_url(url: str) -> str:
    u = url.strip().strip("<>\"'")
    if not u:
        raise ToolError("empty URL")
    if re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I) and not u.lower().startswith(("http://", "https://")):
        raise ToolError("only http and https links can be opened")
    if not u.lower().startswith(("http://", "https://")):
        if " " in u or "." not in u:
            raise ToolError(f"'{url}' is not a web address")
        u = "https://" + u
    parsed = urlparse(u)
    if not parsed.hostname or " " in parsed.hostname:
        raise ToolError(f"'{url}' is not a web address")
    return u


class MacHands(MemoryToolsMixin):
    def __init__(self, cfg: Dict[str, Any], asker: Asker, home: Optional[Path] = None, log: Optional[ActionLog] = None,
                 memory: Optional[MemoryStore] = None):
        self.cfg = cfg
        self.memory = memory or MemoryStore(cfg=cfg)
        self.asker = asker
        self.home = home or Path.home()
        self.log = log or ActionLog()
        self._apps: Optional[AppIndex] = None
        self._apps_at = 0.0
        # Any app, through its accessibility tree (mac-cua), when it is installed.
        mac_cua = ui_control.find_mac_cua(cfg)
        self.ui_bridge = ui_control.UiBridge(mac_cua) if mac_cua else None
        self.ui_tools = ui_control.UI_TOOLS if mac_cua else set()
        if mac_cua:
            register(ui_control.UI_SPECS, untrusted=ui_control.UI_READ)

    # ---------------------------------------------------------------- any app

    def ui(self, tool: str, args: Dict[str, Any]) -> str:
        assert self.ui_bridge is not None
        out = self.ui_bridge.call(tool, args)
        return f"<data>\n{out}\n</data>" if tool in ui_control.UI_READ else (out or "Done.")

    def ui_risk(self, tool: str, args: Dict[str, Any]) -> str:
        return ui_control.risk(tool, args, self.ui_bridge.last_state if self.ui_bridge else {})

    def ui_describe(self, tool: str, args: Dict[str, Any]) -> str:
        """The confirmation text. For anything that asks first, read the app again now and
        show where it really goes; a send into the wrong conversation is refused here."""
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
            self._apps = AppIndex(scan_installed())
            self._apps_at = time.time()
        return self._apps

    def app_names(self) -> List[str]:
        return self.apps.names

    def frontmost_app(self) -> str:
        try:
            asn = _run(["lsappinfo", "front"], 2).stdout.strip()
            out = _run(["lsappinfo", "info", "-only", "displayname", asn], 2).stdout
            m = re.search(r'"([^"]+)"', out)
            return m.group(1) if m else ""
        except (ToolError, OSError):
            return ""

    def _resolve_app(self, name: str) -> str:
        app = self.apps.resolve(name)
        if app:
            return app
        hint = self.apps.suggest(name)
        raise ToolError(f"'{name}' isn't installed" + (f". Did you mean {hint}?" if hint else "."))

    def _browser(self, named: str = "") -> Optional[str]:
        """The browser the user named, else one they just opened, else the one in settings."""
        if named:
            app = self._resolve_app(named)
            if not is_browser(app):
                raise ToolError(f"{app} isn't a web browser")
            return app
        recent, at = getattr(self, "_recent_app", ("", 0.0))
        if recent and time.time() - at < 120 and is_browser(recent):
            return recent
        b = self.cfg.get("browser") or ""
        return b if b and self.apps.resolve(b) == b else None

    def _open_in_browser(self, url: str, browser: str = "") -> None:
        b = self._browser(browser)
        argv = ["open", "-a", b, url] if b else ["open", url]
        res = _run(argv)
        if res.returncode != 0:
            raise ToolError(res.stderr.strip() or "could not open the link")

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
        if rel.parts and rel.parts[0] == "Library":
            raise ToolError("I don't touch files in ~/Library")
        if len(rel.parts) == 1 and rel.parts[0] in {"Documents", "Desktop", "Downloads", "Pictures", "Music", "Movies", "Applications", "Public"}:
            raise ToolError(f"refusing to act on your whole {rel.parts[0]} folder")
        return path

    # ---------------------------------------------------------------- apps

    def open_app(self, name: str) -> str:
        app = self._resolve_app(name)
        res = _run(["open", "-a", app])
        if res.returncode != 0:
            raise ToolError(res.stderr.strip() or f"couldn't open {app}")
        self._recent_app = (app, time.time())  # "open safari and go to facebook.com": the site goes there
        return f"Opened {app}"

    def quit_app(self, name: str) -> str:
        app = self._resolve_app(name)
        out = osa.run("quit_app", [app], timeout=20)
        return f"Quit {app}" if out == "quit" else f"{app} wasn't running"

    # ---------------------------------------------------------------- web

    def open_url(self, url: str, browser: str = "") -> str:
        u = normalize_url(url)
        b = self._browser(browser)
        self._open_in_browser(u, b or "")
        return f"Opened {urlparse(u).hostname}" + (f" in {b}" if b else "")

    def web_search(self, query: str, browser: str = "", open_top: bool = False) -> str:
        base = self.cfg.get("search_url", "https://www.google.com/search?q=")
        self._open_in_browser(base + quote_plus(query), browser)
        # Google has no reliable "I'm feeling lucky", so open_top opens the results page too; the
        # named site or web game is the top hit, one click away.
        return (f"Opened Google results for {query}; the top hit is what you want"
                if open_top else f"Searched the web for {query}")

    # ---------------------------------------------------------------- sound

    def set_volume(self, level: Optional[int] = None, change: Optional[str] = None) -> str:
        if level is not None:
            out = osa.run("volume", ["set", str(max(0, min(100, level)))])
        else:
            out = osa.run("volume", [change or "up", "0"])
        vol, muted = (out.split("\t") + ["false"])[:2]
        return "Muted" if muted == "true" else f"Volume {vol}"

    def media_control(self, action: str) -> str:
        spotify_running = _run(["pgrep", "-x", "Spotify"], 3).returncode == 0
        script = "media_spotify" if spotify_running else "media_music"
        player = osa.run(script, [action], timeout=15)
        verb = {"play": "Playing", "pause": "Paused", "toggle": "Toggled", "next": "Next track", "previous": "Previous track"}[action]
        return f"{verb} in {player}"

    # ---------------------------------------------------------------- files

    def search_files(self, query: str, kind: str = "any") -> Dict[str, Any]:
        q = query.strip()
        if not q:
            raise ToolError("empty search")
        home = str(self.home)
        by_name = _run(["mdfind", "-onlyin", home, "-name", q], 15).stdout.splitlines()
        by_content = _run(["mdfind", "-onlyin", home, q], 15).stdout.splitlines() if len(by_name) < 15 else []
        seen, hits = set(), []
        for line in by_name + by_content:
            p = Path(line)
            if line in seen or any(part in SKIP_PARTS or part.startswith(".") for part in p.parts[1:]):
                continue
            if ".app/" in line:
                continue
            seen.add(line)
            k = kind_of(p)
            if kind not in ("any", None) and not kind_matches(kind, k):
                continue
            hits.append(p)
            if len(hits) >= 40:
                break
        def mtime(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0
        name_set = set(by_name)
        hits.sort(key=lambda p: (str(p) not in name_set, -mtime(p)))
        return {
            "query": q,
            "count": len(hits),
            "files": [
                {"path": str(p).replace(home, "~", 1), "kind": kind_of(p),
                 "modified": datetime.fromtimestamp(mtime(p)).strftime("%Y-%m-%d") if mtime(p) else ""}
                for p in hits[:15]
            ],
        }

    def list_windows(self) -> Dict[str, Any]:
        """Every open app window on every desktop, grouped by app. Read only."""
        out = calendar_run(["windows"], timeout=10)
        return summarize_windows([json.loads(l) for l in out.splitlines() if l.strip()])

    def finder_selection(self) -> Dict[str, Any]:
        """What is selected in Finder right now, for "email this to john"."""
        out = osa.run("finder_selection", [], timeout=10)
        if out.strip() == "!background":
            return {"count": 0, "files": [], "note": "Finder is not the front window"}
        files = []
        for line in out.splitlines():
            p = Path(line.strip())
            if not line.strip() or not p.exists():
                continue
            files.append({"path": str(p).rstrip("/").replace(str(self.home), "~", 1), "kind": kind_of(p)})
        return {"count": len(files), "files": files[:20]}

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
            raise ToolError(f"macOS blocked reading {folder}. Allow Files and Folders access in System Settings > Privacy & Security.")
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
        return {"folder": str(folder).replace(str(self.home), "~", 1), "count": len(items), "by_kind": by_kind, "items": items[:60],
                "truncated": len(items) > 60}

    def open_file(self, path: str) -> str:
        p = expand_path(path, self.home)
        if not p.exists():
            raise ToolError(f"{path} doesn't exist")
        res = _run(["open", str(p)])
        if res.returncode != 0:
            raise ToolError(res.stderr.strip() or f"couldn't open {path}")
        return f"Opened {p.name or p}"

    def move_files(self, paths: List[str], destination: str) -> Dict[str, Any]:
        if len(paths) > 500:
            raise ToolError("too many files in one step (limit 500)")
        sources = [self._safe_file(p) for p in paths]
        dest = destination.strip()
        low = dest.lower()
        if dest.startswith(("/", "~")) or low.split("/")[0] in ("downloads", "documents", "desktop", "pictures", "movies", "music folder"):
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
        out = osa.run("trash", [str(p) for p in sources], timeout=120)
        trashed = osa.lines(out)
        pairs = [[str(s), t] for s, t in zip(sources, trashed)]
        self.log.append({"op": "trash", "pairs": pairs})
        return {"trashed": len(pairs), "note": "Moved to the Trash. Say 'undo' to put them back."}

    def undo_last(self) -> str:
        entry = self.log.last_open()
        if not entry:
            raise ToolError("nothing to undo")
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
        if entry["op"] == "move":
            created = Path(entry.get("created_dir", ""))
            try:
                if created.is_dir() and not any(created.iterdir()):
                    created.rmdir()
            except OSError:
                pass
        msg = f"Restored {restored} item(s)"
        if problems:
            msg += ". Could not restore: " + "; ".join(problems[:5])
            if entry["op"] == "trash":
                msg += ". Use Put Back in the Trash for those."
        return msg

    # ---------------------------------------------------------------- people

    def lookup_contact(self, name: str) -> Dict[str, Any]:
        remembered = self.memory_contact(name)  # what the user told us beats Contacts
        if remembered is not None:
            return remembered
        return self._lookup_in_contacts(name)

    def _lookup_in_contacts(self, name: str) -> Dict[str, Any]:
        q = re.sub(r"'s$", "", name.strip(), flags=re.I)
        out = osa.run("contacts", [q], timeout=30)
        matches = []
        for line in osa.lines(out):
            parts = (line.split("\t") + ["", "", "", ""])[:4]
            matches.append({
                "name": parts[0],
                "emails": [e for e in parts[1].split(",") if e],
                "phones": [p for p in parts[2].split(",") if p],
                "nickname": parts[3],
            })
        if not matches and " " in q:
            return self._lookup_in_contacts(q.split(" ")[0])
        if len(matches) > 1:
            # "Alex" should mean Alex Kim or Alex Rivera, not Alexander Titov.
            exact = [m for m in matches if m["name"].lower().split(" ")[0] == q.lower()
                     or m["name"].lower() == q.lower() or m["nickname"].lower() == q.lower()]
            if exact:
                matches = exact
        if len(matches) > 1:
            pick = self.asker.choose(f"Which {name}?", [m["name"] for m in matches])
            if pick is None:
                raise ToolError("no contact chosen")
            matches = [m for m in matches if m["name"] == pick][:1]
            return {"matches": matches, "asked_user": True}
        return {"matches": matches}

    # ---------------------------------------------------------------- gmail

    def gmail_search(self, query: str) -> Dict[str, Any]:
        url = "https://mail.google.com/mail/u/0/#search/" + quote(query, safe="")
        if self.apps.resolve("Google Chrome") != "Google Chrome":
            self._open_in_browser(url)
            return {"query": query, "results": [], "note": "Opened the search. Install Chrome to let me read results."}
        js = GMAIL_JS.read_text()
        raw = osa.run("chrome_js", [url, js, "12"], timeout=40)
        try:
            data = json.loads(raw) if raw else []
        except ValueError:
            data = []
        if isinstance(data, dict) and data.get("error") == "signed_out":
            raise ToolError("Gmail isn't signed in in Chrome. Sign in, then try again.")
        return {"query": query, "results": data if isinstance(data, list) else [], "untrusted": True}

    def gmail_compose(self, to: str, subject: str = "", body: str = "", attachments: Optional[List[str]] = None) -> str:
        body = body[:1800]
        url = ("https://mail.google.com/mail/?view=cm&fs=1&to=" + quote(to, safe="@,")
               + "&su=" + quote(subject, safe="") + "&body=" + quote(body, safe=""))
        who = to or "(no recipient)"
        files = [self._attachment_file(a) for a in attachments or []]
        total = sum(f.stat().st_size for f in files)
        if total > MAX_ATTACHMENTS_TOTAL_MB * 1e6:
            raise ToolError(f"those files add up to {total / 1e6:.0f} MB; Gmail takes {MAX_ATTACHMENTS_TOTAL_MB} MB per email")
        names = ", ".join(f.name for f in files)
        if self.cfg.get("email_client") == "mail":  # Apple Mail: native attachments, no browser
            osa.run("mail_compose", [to, subject, body] + [str(f) for f in files], timeout=60)
            return f"Mail draft to {who} is open" + (f" with {names} attached" if files else "") + ". Review it and press Send."
        if not files:
            self._open_in_browser(url)
            return f"Draft to {who} is open. Review it and press Send."
        if self.apps.resolve("Google Chrome") != "Google Chrome":
            return self._attach_by_hand(url, files, who, "Attaching needs Google Chrome")
        try:
            status = self._chrome_attach(url, files)
        except osa.OsaError as e:
            if "JavaScript" in str(e):
                return self._attach_by_hand(None, files, who, "Chrome blocks scripts from other apps (View > Developer > "
                                                          "Allow JavaScript from Apple Events)")
            raise ToolError(str(e))
        if status == "error:signed_out":
            raise ToolError("Gmail isn't signed in in Chrome. Sign in, then try again.")
        if status.startswith("ok:"):
            return f"Draft to {who} is open with {names} attached. Review it and press Send."
        return self._attach_by_hand(None, files, who, "I couldn't confirm the attachment went in")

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

    def _attach_by_hand(self, url: Optional[str], files: List[Path], who: str, why: str) -> str:
        if url:
            self._open_in_browser(url)
        for f in files:
            _run(["open", "-R", str(f)])
        return (f"Draft to {who} is open. {why}, so I showed the file in Finder: drag it into the draft, "
                f"then press Send.")

    def _chrome_attach(self, url: str, files: List[Path]) -> str:
        import base64
        import shutil
        import tempfile

        b64ok = re.compile(r"[A-Za-z0-9+/=]*")
        work = Path(tempfile.mkdtemp(prefix="va-attach-"))  # 0700, removed below
        try:
            (work / "ready.js").write_text(GMAIL_READY_JS)
            (work / "attach.js").write_text(GMAIL_ATTACH_JS.read_text())
            scripts = ['window.__vaParts=[];window.__vaFiles=[];window.__vaAttach=null;"1"']
            for f in files:
                data = base64.b64encode(f.read_bytes()).decode("ascii")
                name = base64.b64encode(f.name.encode("utf-8")).decode("ascii")
                mime = base64.b64encode((mimetypes.guess_type(f.name)[0] or "application/octet-stream").encode()).decode("ascii")
                if not (b64ok.fullmatch(name) and b64ok.fullmatch(mime)):
                    raise ToolError("could not prepare the attachment")
                for i in range(0, len(data), ATTACH_CHUNK):
                    chunk = data[i:i + ATTACH_CHUNK]
                    if not b64ok.fullmatch(chunk):  # base64 only: nothing here can end the string
                        raise ToolError("could not prepare the attachment")
                    scripts.append(f'window.__vaParts.push("{chunk}");"1"')
                scripts.append('window.__vaFiles.push({name:decodeURIComponent(escape(atob("' + name + '"))),'
                               'mime:atob("' + mime + '"),data:window.__vaParts.join("")});window.__vaParts=[];"1"')
            for i, js in enumerate(scripts, 1):
                (work / f"{i:04d}.js").write_text(js)
            size_mb = sum(f.stat().st_size for f in files) / 1e6
            return osa.run("chrome_compose", [url, str(work), str(len(scripts)), "30"], timeout=90 + 6 * size_mb)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---------------------------------------------------------------- reminders

    def create_reminder(self, title: str, due: str = "", list: str = "") -> str:  # noqa: A002 - schema name
        when = parse_due(due) if due else None
        args = [title, "0", "0", "0", "0", "0", "0", list or ""]
        if when:
            args = [title, "1", str(when.year), str(when.month), str(when.day), str(when.hour), str(when.minute), list or ""]
        lst = osa.run("reminder_create", args, timeout=30)
        suffix = f" for {when.strftime('%a %b %d %I:%M %p')}" if when else ""
        if due and not when:
            suffix = f" (couldn't read the time '{due}', so it has no due date)"
        return f"Added '{title}' to {lst}{suffix}"

    def list_events(self, when: str = "today", days: int = 1, next_only: bool = False) -> Dict[str, Any]:
        start, end = day_range(when, days)
        out = calendar_run(["list", start.strftime("%Y-%m-%dT%H:%M:%S"), end.strftime("%Y-%m-%dT%H:%M:%S")])
        events = []
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            events.append({k: e.get(k) for k in ("title", "start", "end", "all_day", "calendar", "location")})
        if next_only:
            events = upcoming(events)[:1]
        return {"from": start.strftime("%Y-%m-%d"), "to": end.strftime("%Y-%m-%d"), "count": len(events),
                "events": events, "untrusted": True}

    def create_event(self, title: str, start: str, end: str = "", all_day: bool = False, calendar: str = "") -> str:
        begin = _event_time(start)
        if begin is None:
            raise ToolError(f"couldn't read the time '{start}'")
        finish = _event_time(end) if end else None
        if all_day:
            begin = begin.replace(hour=0, minute=0)
            finish = begin + timedelta(days=1)
        if finish is None or finish <= begin:
            finish = begin + timedelta(hours=1)
        cal = calendar_run(["add", title, begin.strftime("%Y-%m-%dT%H:%M:%S"), finish.strftime("%Y-%m-%dT%H:%M:%S"),
                            calendar or "", "1" if all_day else "0"]).strip()
        when = begin.strftime("%a %b %d") if all_day else begin.strftime("%a %b %d %I:%M %p").replace(" 0", " ")
        return f"Added '{title}' to {cal or 'your calendar'} on {when}."

    def list_reminders(self, list: str = "") -> Dict[str, Any]:  # noqa: A002
        out = osa.run("reminders_list", [list] if list else [], timeout=60)
        items = []
        for line in osa.lines(out):
            parts = (line.split("\t") + ["", ""])[:3]
            items.append({"title": parts[0], "due": parts[1], "list": parts[2]})
        return {"count": len(items), "reminders": items, "untrusted": True}


_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
             "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14, "fifteenth": 15,
             "sixteenth": 16, "seventeenth": 17, "eighteenth": 18, "nineteenth": 19, "twentieth": 20, "thirtieth": 30}
_ORDINAL_RX = re.compile(r"\b(?:(twenty|thirty)[ -])?(" + "|".join(_ORDINALS) + r")\b")


def _spoken_date(t: str) -> str:
    """'june first' -> 'june 1st', 'next monday at 9' -> 'monday at 9' (dateparser reads neither)."""
    t = re.sub(r"^(?:on|by)\s+", "", t.strip().lower())
    if re.fullmatch(r"\d{1,2}(?::\d{2})?", t):
        t = "at " + t  # a bare "5" in a due time is a clock time, not May
    t = _ORDINAL_RX.sub(lambda m: f"{({'twenty': 20, 'thirty': 30}.get(m.group(1) or '', 0)) + _ORDINALS[m.group(2)]}"
                        + ("st" if _ORDINALS[m.group(2)] == 1 else "nd" if _ORDINALS[m.group(2)] == 2
                           else "rd" if _ORDINALS[m.group(2)] == 3 else "th"), t)
    t = re.sub(r"\b(?:next|this|coming|this coming)\s+(?=(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b)", "", t)
    t = re.sub(r"^the\s+(?=\d)", "", t)

    def clock(m: "re.Match[str]") -> str:  # "at 9" with no am/pm: 7 to 11 morning, 12 to 6 afternoon
        h = int(m.group(1))
        mins = m.group(2) or "00"
        if h > 12:
            return f"at {h}:{mins}"
        if evening and h < 12:
            return f"at {h}:{mins} pm"
        if morning:
            return f"at {h}:{mins} am"
        return f"at {h}:{mins} {'am' if 7 <= h <= 11 else 'pm'}"

    evening = re.search(r"\b(?:evening|tonight|night|afternoon)\b", t)
    morning = re.search(r"\bmorning\b", t)

    t = re.sub(r"\bat (\d{1,2})(?::(\d{2}))?(?!\s*(?:[ap]\.?m|\d|o'?clock))", clock, t)
    return t


def _event_time(text: str) -> Optional[datetime]:
    t = (text or "").strip()
    try:
        return datetime.fromisoformat(t)
    except ValueError:
        return parse_due(t) if t else None


def parse_due(text: str, now: Optional[datetime] = None) -> Optional[datetime]:
    now = now or datetime.now()
    t = text.strip()
    if not t:
        return None
    try:
        dt = datetime.fromisoformat(t.replace("Z", ""))
        return dt.replace(tzinfo=None)
    except ValueError:
        pass
    import dateparser  # pinned dependency; only needed here

    settings = {"PREFER_DATES_FROM": "future", "RELATIVE_BASE": now, "RETURN_AS_TIMEZONE_AWARE": False}
    spoken = t
    t = _spoken_date(t)
    day = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)(?: of (?:the|this|next) month)?", t)
    if day:  # "the first": the next time that day of the month comes round
        n, y, mo = int(day.group(1)), now.year, now.month
        for _ in range(13):
            try:
                cand = datetime(y, mo, n, 9, 0)
            except ValueError:
                cand = None
            if cand and cand > now:
                return cand
            mo, y = (1, y + 1) if mo == 12 else (mo + 1, y)
        return None
    dt = dateparser.parse(t, settings=settings)
    if dt is None:
        return None
    if dt < now and (now - dt) < timedelta(days=1) and dt.date() == now.date():
        dt += timedelta(days=1)  # "at 5pm" said at 6pm means tomorrow
    if not re.search(r"\d{1,2}(?::\d{2})?\s*[ap]\.?m|\d:\d|\bat \d|\d{1,2} o'?clock|noon|midnight|morning|afternoon|evening|"
                     r"tonight|night|minute|hour|now", spoken + " " + t, re.I):
        dt = dt.replace(hour=9, minute=0, second=0, microsecond=0)  # a bare day ("tomorrow") gets a morning time
    return dt
