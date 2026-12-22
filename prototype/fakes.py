"""Dry-run hands: realistic canned results, no side effects. Used by the eval
and by `va say --dry-run`. The fake world matches tests/commands.jsonl."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .apps import AppIndex
from .memory import MemoryStore, MemoryToolsMixin
from .tools import Asker, ToolError, expand_path
from .tools_mac import kind_matches, normalize_url

FAKE_APPS = [
    "Safari", "Google Chrome", "Slack", "Spotify", "Music", "Mail", "Messages", "Notes", "Reminders",
    "Calendar", "Finder", "Terminal", "System Settings", "Visual Studio Code", "Zoom", "Microsoft Teams",
    "Telegram", "Preview", "Photos", "Calculator", "Notion", "Figma", "1Password", "Microsoft Word",
    "Microsoft Excel", "Keynote", "Pages", "Numbers", "FaceTime", "Maps", "Activity Monitor",
]

FAKE_CONTACTS = [
    {"name": "John Appleseed", "emails": ["john@example.com"], "phones": ["+1 555 0100"], "nickname": ""},
    {"name": "Sarah Chen", "emails": ["sarah.chen@example.com"], "phones": [], "nickname": ""},
    {"name": "Alex Kim", "emails": ["alex@example.com"], "phones": [], "nickname": ""},
    {"name": "Alex Rivera", "emails": ["alex.rivera@example.com"], "phones": [], "nickname": ""},
    {"name": "Alexander Titov", "emails": ["alexander.titov@example.com"], "phones": ["+44 7700 900123"], "nickname": ""},
    {"name": "Priya Jain", "emails": ["mom@example.com"], "phones": [], "nickname": "Mom"},
    {"name": "Oleh Petrenko", "emails": ["oleh@example.com"], "phones": [], "nickname": ""},
]

FAKE_FILES = {
    "~/Downloads": [
        ("invoice-march.pdf", "pdf", 12), ("invoice-april.pdf", "pdf", 45), ("resume-2026.pdf", "pdf", 3),
        ("Screenshot 2026-11-02.png", "image", 45), ("Screenshot 2026-12-01.png", "image", 16),
        ("Screenshot 2026-12-15.png", "image", 2), ("Zoom.pkg", "installer", 90), ("Docker.dmg", "installer", 60),
        ("Slack-4.41.dmg", "installer", 33), ("notes.txt", "document", 1), ("archive.zip", "archive", 120),
    ],
    "~/Documents": [
        ("taxes-2025.pdf", "pdf", 200), ("budget-q3.xlsx", "spreadsheet", 70), ("project-plan.docx", "document", 9),
    ],
    "~/Desktop": [("todo.md", "document", 4), ("Screenshot 2026-12-16.png", "image", 1)],
}

FAKE_REMINDERS = [
    {"title": "Call dentist", "due": "2026-12-18T10:00:00", "list": "Reminders"},
    {"title": "Clinic prep: fasting from midnight", "due": "", "list": "Health"},
    {"title": "Pay rent", "due": "2026-12-31T09:00:00", "list": "Reminders"},
]

FAKE_MAIL = [
    {"from": "Sarah Chen", "email": "sarah.chen@example.com", "subject": "Q3 budget review", "snippet": "Can you look at the numbers before Friday?", "date": "Dec 15"},
    {"from": "John Appleseed", "email": "john@example.com", "subject": "Friday meeting", "snippet": "Are we still on for Friday at 10?", "date": "Dec 14"},
    {"from": "United Airlines", "email": "receipts@united.example", "subject": "Your flight confirmation", "snippet": "Confirmation ABC123, SFO to NRT", "date": "Dec 10"},
]


# A chat app's window as mac-cua reads it: the shape every app comes back in.
FAKE_WINDOW = """App=com.example.chat (pid 900)
Window: "Chat", App: Chat.

0 standard window Chat
	1 button New Message
	2 text field (settable, string) Search
	3 row (selectable) Sarah Chen
	4 row (selectable) John Appleseed
	5 text area (settable, string) Message
	8 container Description: Messages in chat with Sarah Chen
	6 button Send
	7 button Delete Conversation"""


class FakeUi:
    def __init__(self) -> None:
        self.last_state: Dict[str, str] = {}

    def call(self, tool: str, args: Dict[str, Any]) -> str:
        if tool == "list_apps":
            return "<data>\nChat \u2014 com.example.chat [running]\n  window_id=1, title='Chat'\n</data>"
        if tool == "get_app_state":
            self.last_state[str(args.get("app", "")).strip().lower()] = FAKE_WINDOW
            return "<data>\n" + FAKE_WINDOW + "\n</data>"
        from .ui_control import resolve
        resolve(args, self.last_state)  # a name that matches nothing fails here, as on a real Mac
        return "Done."


class FakeHands(MemoryToolsMixin):
    def __init__(self, asker: Asker, memory: Optional[MemoryStore] = None):
        self.asker = asker
        # Dry runs never touch the user's real memory file.
        self.memory = memory or MemoryStore(ephemeral=True)
        self.apps = AppIndex(FAKE_APPS)
        self.calls: List[str] = []
        from . import ui_control
        from .tool_specs import register
        self.ui_bridge = FakeUi()
        self.ui_tools = ui_control.UI_TOOLS
        register(ui_control.UI_SPECS, untrusted=ui_control.UI_READ)

    def ui(self, tool: str, args: Dict[str, Any]) -> str:
        self.calls.append(f"{tool} {args}")
        return self.ui_bridge.call(tool, args)

    def ui_risk(self, tool: str, args: Dict[str, Any]) -> str:
        from . import ui_control
        return ui_control.risk(tool, args, self.ui_bridge.last_state)

    def ui_describe(self, tool: str, args: Dict[str, Any]) -> str:
        from . import ui_control
        convo = ui_control.check_recipient(tool, args, self.ui_bridge.last_state.get(str(args.get("app", "")).strip().lower(), ""))
        return ui_control.describe(tool, args, self.ui_bridge.last_state) + (f"\nOpen conversation: {convo}" if convo else "")

    def app_names(self) -> List[str]:
        return self.apps.names

    def frontmost_app(self) -> str:
        return "Finder"

    def _app(self, name: str) -> str:
        app = self.apps.resolve(name)
        if not app:
            hint = self.apps.suggest(name)
            raise ToolError(f"'{name}' isn't installed" + (f". Did you mean {hint}?" if hint else "."))
        return app

    def open_app(self, name: str) -> str:
        return f"Opened {self._app(name)}"

    def quit_app(self, name: str) -> str:
        return f"Quit {self._app(name)}"

    def open_url(self, url: str, browser: str = "") -> str:
        return f"Opened {normalize_url(url)}" + (f" in {browser}" if browser else "")

    def web_search(self, query: str, browser: str = "", open_top: bool = False) -> str:
        return f"Opened the top web result for {query}" if open_top else f"Searched the web for {query}"

    def set_volume(self, level: Optional[int] = None, change: Optional[str] = None) -> str:
        return f"Volume {level}" if level is not None else f"Volume {change}"

    def media_control(self, action: str) -> str:
        return f"{action} in Music"

    def _all_files(self) -> List[Dict[str, Any]]:
        out = []
        for folder, files in FAKE_FILES.items():
            for name, kind, age in files:
                out.append({"path": f"{folder}/{name}", "kind": kind, "age_days": age})
        return out

    def search_files(self, query: str, kind: str = "any") -> Dict[str, Any]:
        words = [w for w in query.lower().replace("-", " ").split() if len(w) > 2]
        hits = [f for f in self._all_files()
                if any(w.rstrip("s") in f["path"].lower() for w in words) and kind_matches(kind, f["kind"])]
        return {"query": query, "count": len(hits), "files": hits[:15]}

    selection = ["~/Downloads/invoice-march.pdf"]

    def list_windows(self) -> Dict[str, Any]:
        from .tools_mac import summarize_windows
        return summarize_windows([
            {"app": "Visual Studio Code", "process": "Code", "on_screen": True, "title": "app.py - voice-agent"},
            {"app": "Visual Studio Code", "process": "Code", "on_screen": False, "title": "README.md - notes"},
            {"app": "Google Chrome", "process": "Google Chrome", "on_screen": True, "title": "Inbox - Gmail"},
            {"app": "Google Chrome", "process": "Google Chrome", "on_screen": False, "title": ""},
            {"app": "Finder", "process": "Finder", "on_screen": True, "title": "Downloads"},
        ])

    def finder_selection(self) -> Dict[str, Any]:
        kinds = {f"{folder}/{name}": kind for folder, files in FAKE_FILES.items() for name, kind, _ in files}
        files = [{"path": p, "kind": kinds.get(p, "document")} for p in self.selection]
        return {"count": len(files), "files": files}

    def list_folder(self, path: str, older_than_days: Optional[int] = None, sort: str = "newest") -> Dict[str, Any]:
        folder = str(expand_path(path)).replace(str(expand_path("~")), "~", 1).replace("\\", "/")
        if folder not in FAKE_FILES:
            raise ToolError(f"{path} is not a folder")
        items = [{"path": f"{folder}/{n}", "kind": k, "age_days": a} for n, k, a in FAKE_FILES[folder]
                 if older_than_days is None or a >= older_than_days]
        items.sort(key=lambda x: x["age_days"], reverse=(sort == "oldest"))
        by_kind: Dict[str, int] = {}
        for it in items:
            by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
        return {"folder": folder, "count": len(items), "by_kind": by_kind, "items": items}

    def open_file(self, path: str) -> str:
        return f"Opened {path}"

    def move_files(self, paths: List[str], destination: str) -> Dict[str, Any]:
        return {"moved": len(paths), "destination": destination}

    def trash_files(self, paths: List[str]) -> Dict[str, Any]:
        return {"trashed": len(paths)}

    def undo_last(self) -> str:
        return "Restored 3 item(s)"

    def lookup_contact(self, name: str) -> Dict[str, Any]:
        remembered = self.memory_contact(name)  # what the user told us beats Contacts
        if remembered is not None:
            return remembered
        return self._lookup_in_contacts(name)

    def _lookup_in_contacts(self, name: str) -> Dict[str, Any]:
        q = name.lower().strip()
        if q.endswith("'s"):
            q = q[:-2]
        matches = [c for c in FAKE_CONTACTS if q in c["name"].lower() or (c["nickname"] and q == c["nickname"].lower())]
        if not matches and " " in q:
            return self._lookup_in_contacts(q.split(" ")[0])
        # "Alex" matches Alex Kim and Alex Rivera; "Alexander Titov" is a full name.
        if len(matches) > 1:
            exact = [c for c in matches if c["name"].lower().split(" ")[0] == q
                     or c["name"].lower() == q or c["nickname"].lower() == q]
            if exact:
                matches = exact
        if len(matches) > 1:
            pick = self.asker.choose(f"Which {name}?", [c["name"] for c in matches])
            matches = [c for c in matches if c["name"] == pick][:1]
            return {"matches": matches, "asked_user": True}
        return {"matches": matches}

    def gmail_search(self, query: str) -> Dict[str, Any]:
        words = [w for w in query.lower().replace("from:", " ").split() if len(w) > 2]
        hits = [m for m in FAKE_MAIL if any(w in (m["from"] + m["email"] + m["subject"] + m["snippet"]).lower() for w in words)]
        return {"query": query, "results": hits or FAKE_MAIL[:2], "untrusted": True}

    def gmail_compose(self, to: str, subject: str = "", body: str = "", attachments: Optional[List[str]] = None) -> str:
        att = attachments or []
        home = str(expand_path("~"))
        known = {f"{folder}/{n}" for folder, items in FAKE_FILES.items() for n, _, _ in items}
        for a in att:
            if str(expand_path(a)).replace(home, "~", 1).replace("\\", "/") not in known:
                raise ToolError(f"{a} doesn't exist")
        names = ", ".join(a.rsplit("/", 1)[-1] for a in att)
        return f"Draft to {to} is open" + (f" with {names} attached." if att else ".")

    def list_events(self, when: str = "today", days: int = 1, next_only: bool = False) -> Dict[str, Any]:
        from datetime import timedelta
        from .tools_mac import day_range, upcoming
        start, end = day_range(when, days)
        events, d = [], start
        while d < end:
            if d.weekday() < 5:
                events.append({"title": "Standup", "start": d.replace(hour=9, minute=30).isoformat(timespec="seconds"),
                               "end": d.replace(hour=9, minute=45).isoformat(timespec="seconds"), "all_day": False,
                               "calendar": "Work", "location": ""})
            if d.weekday() == 4:
                events.append({"title": "Q3 budget review with Sarah", "start": d.replace(hour=15).isoformat(timespec="seconds"),
                               "end": d.replace(hour=16).isoformat(timespec="seconds"), "all_day": False,
                               "calendar": "Work", "location": "Zoom"})
            d += timedelta(days=1)
        if next_only:
            events = upcoming(events)[:1]
        return {"from": start.strftime("%Y-%m-%d"), "to": end.strftime("%Y-%m-%d"), "count": len(events),
                "events": events, "untrusted": True}

    def create_event(self, title: str, start: str, end: str = "", all_day: bool = False, calendar: str = "") -> str:
        from .tools_mac import _event_time
        if _event_time(start) is None:
            raise ToolError(f"couldn't read the time '{start}'")
        return f"Added '{title}' to your calendar."

    def create_reminder(self, title: str, due: str = "", list: str = "") -> str:  # noqa: A002
        return f"Added '{title}'"

    def list_reminders(self, list: str = "") -> Dict[str, Any]:  # noqa: A002
        items = [r for r in FAKE_REMINDERS if not list or r["list"].lower() == list.lower()]
        return {"count": len(items), "reminders": items, "untrusted": True}
