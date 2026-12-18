"""Tool definitions shown to the model: name, short routing description, JSON
schema and risk level. Data only, so the eval, the LLM client and the docs all
read one source.

Risk levels (SPEC section 5, tool layer):
  read  only looks, runs immediately
  low   easy to undo, runs immediately
  high  sends, moves, deletes or changes data, always asks first
"""
from __future__ import annotations

from typing import Any, Dict, List, Iterable

ToolSpec = Dict[str, Any]

TOOL_SPECS: List[ToolSpec] = [
    {
        "name": "open_app",
        "risk": "low",
        "description": "Open or switch to a Mac app by name.",
        "schema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "App name, e.g. Safari"}},
            "required": ["name"],
        },
    },
    {
        "name": "quit_app",
        "risk": "high",
        "description": "Quit a running app.",
        "schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "open_url",
        "risk": "low",
        "description": "Open a website or web app in the browser.",
        "schema": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "Full URL or domain"},
                           "browser": {"type": "string", "description": "Only when the user names a browser (Safari, Firefox...)"}},
            "required": ["url"],
        },
    },
    {
        "name": "web_search",
        "risk": "low",
        "description": "Search the web in the browser. Use for questions that need the internet.",
        "schema": {
            "type": "object",
            "properties": {"query": {"type": "string"},
                           "open_top": {"type": "boolean",
                                        "description": "Go straight to the top result: to open a site, web app or web game by name"}},
            "required": ["query"],
        },
    },
    {
        "name": "set_volume",
        "risk": "low",
        "description": "Set system volume to a level 0-100, or change it up, down, mute, unmute.",
        "schema": {
            "type": "object",
            "properties": {
                "level": {"type": "integer", "minimum": 0, "maximum": 100},
                "change": {"type": "string", "enum": ["up", "down", "mute", "unmute"]},
            },
        },
    },
    {
        "name": "media_control",
        "risk": "low",
        "description": "Control music playback.",
        "schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["play", "pause", "toggle", "next", "previous"]}
            },
            "required": ["action"],
        },
    },
    {
        "name": "search_files",
        "risk": "read",
        "description": "Find files on this Mac by name or content.",
        "schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "kind": {"type": "string", "enum": ["any", "pdf", "image", "document", "folder", "spreadsheet", "presentation", "archive"]},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_windows",
        "risk": "read",
        "description": "Every open window on the Mac, on all desktops, grouped by app with window titles. "
                       "Use it for questions like how many windows of an app are open or what is open right now; "
                       "match the app the user named to the app names it returns, then reply with the answer.",
        "schema": {"type": "object", "properties": {}},
    },
    {
        "name": "finder_selection",
        "risk": "read",
        "description": "The files the user has selected in Finder right now. Use it when they say 'this file' or 'these'.",
        "schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_folder",
        "risk": "read",
        "description": "List files in a folder such as Downloads or Desktop, with type and age.",
        "schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Folder path or name, e.g. Downloads"},
                "older_than_days": {"type": "integer", "minimum": 0},
                "sort": {"type": "string", "enum": ["newest", "oldest"], "description": "Order by age; default newest first"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "open_file",
        "risk": "low",
        "description": "Open a file or folder by path.",
        "schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "move_files",
        "risk": "high",
        "description": "Move files into a folder. Creates the folder if needed.",
        "schema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "destination": {"type": "string"},
            },
            "required": ["paths", "destination"],
        },
    },
    {
        "name": "trash_files",
        "risk": "high",
        "description": "Move files to the Trash. Never deletes permanently.",
        "schema": {
            "type": "object",
            "properties": {"paths": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
            "required": ["paths"],
        },
    },
    {
        "name": "lookup_contact",
        "risk": "read",
        "description": "Look up a person in Contacts. Returns emails and phone numbers.",
        "schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "gmail_search",
        "risk": "read",
        "description": "Search Gmail in the browser and read the matching rows. The query takes Gmail operators such as in:inbox, is:unread, from:NAME, newer_than:1h.",
        "schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "gmail_compose",
        "risk": "low",
        "description": "Open a pre-filled Gmail draft, optionally with files attached. The user presses Send.",
        "schema": {
            "type": "object",
            "properties": {
                "to": {"type": "string",
                       "description": "An address the user said, or the person's name as said (\"Charles\"). "
                                      "Names are looked up in Contacts and Gmail. Never make up an address."},
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "attachments": {"type": "array", "items": {"type": "string"},
                                "description": "Exact file paths from search_files or list_folder results; at most 5"},
            },
            "required": ["to"],
        },
    },
    {
        "name": "create_reminder",
        "risk": "high",
        "description": "Add a reminder to Apple Reminders, optionally due at a time.",
        "schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "due": {"type": "string", "description": "ISO time like 2026-12-18T17:00, or empty"},
                "list": {"type": "string"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "list_events",
        "risk": "read",
        "description": "Read Apple Calendar events for a day or a range.",
        "schema": {
            "type": "object",
            "properties": {
                "when": {"type": "string", "description": "today, tomorrow, friday, this week, next week, or a date like 2026-12-18"},
                "days": {"type": "integer", "description": "how many days from 'when', default 1"},
                "next_only": {"type": "boolean", "description": "only the next event that has not started yet"},
            },
        },
    },
    {
        "name": "create_event",
        "risk": "high",
        "description": "Add an event to Apple Calendar. Use it for meetings, appointments and plans at a time; use create_reminder for tasks.",
        "schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "start": {"type": "string", "description": "ISO time like 2026-12-18T15:00, or a date for an all-day event"},
                "end": {"type": "string", "description": "ISO end time, or empty for one hour"},
                "all_day": {"type": "boolean"},
                "calendar": {"type": "string"},
            },
            "required": ["title", "start"],
        },
    },
    {
        "name": "list_reminders",
        "risk": "read",
        "description": "Read open reminders, optionally from one list.",
        "schema": {
            "type": "object",
            "properties": {"list": {"type": "string"}},
        },
    },
    {
        "name": "remember",
        "risk": "low",
        "description": "Save a fact the user explicitly asked you to remember (a person's email, the user's own details). Never for passwords, keys or card numbers.",
        "schema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "'me' for the user, or a person's name"},
                "key": {"type": "string", "description": "e.g. email, phone, birthday, note"},
                "value": {"type": "string"},
            },
            "required": ["key", "value"],
        },
    },
    {
        "name": "recall",
        "risk": "read",
        "description": "Look up what was saved in memory about a person or about the user. Empty query lists everything.",
        "schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "e.g. sarah's email, my phone"}},
        },
    },
    {
        "name": "forget",
        "risk": "high",
        "description": "Delete saved memories matching the words, e.g. sarah's email. 'everything' deletes all.",
        "schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "undo_last",
        "risk": "high",
        "description": "Undo the last file move or trash done by this assistant.",
        "schema": {"type": "object", "properties": {}},
    },
]

# Pseudo-tools: control flow for the agent loop, never executed against the OS
# and never counted as actions in the eval.
PSEUDO_SPECS: List[ToolSpec] = [
    {
        "name": "reply",
        "risk": "read",
        "description": "Tell the user something: an answer, a result, or why you cannot do it.",
        "schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "no_action",
        "risk": "read",
        "description": "The words are plain dictation or chatter, not a command. Do nothing.",
        "schema": {"type": "object", "properties": {}},
    },
]

# Tools whose results carry text an outsider controls (email, file names,
# reminders). Once one has run, the agent loop treats the context as tainted and
# refuses tools that change memory.
UNTRUSTED_TOOLS = {"list_windows", "gmail_search", "list_reminders", "list_folder", "search_files", "finder_selection", "list_events"}
TAINT_BLOCKED = {"remember", "forget"}

PSEUDO_TOOLS = {s["name"] for s in PSEUDO_SPECS}
SPECS_BY_NAME: Dict[str, ToolSpec] = {s["name"]: s for s in TOOL_SPECS + PSEUDO_SPECS}


# Tools where the same call twice is not a loop: the screen changes between reads, and in an app
REPEATABLE = {"get_app_state", "list_apps", "click", "press_key", "scroll"}  # in an app, pressing "2" twice is normal


def register(specs: List[ToolSpec], untrusted: Iterable[str] = ()) -> None:
    """Add tools that a component offers at runtime (app control through accessibility)."""
    for s in specs:
        if s["name"] not in SPECS_BY_NAME:
            TOOL_SPECS.append(s)
            SPECS_BY_NAME[s["name"]] = s
    UNTRUSTED_TOOLS.update(untrusted)


def risk_of(name: str) -> str:
    spec = SPECS_BY_NAME.get(name)
    # Unknown tools (for example from a user-added MCP server) are high risk.
    return spec["risk"] if spec else "high"


def risk_of_call(tool: str, args: Dict[str, Any]) -> str:
    """A draft is low risk; a draft carrying files out of the Mac asks first."""
    if tool == "gmail_compose" and args.get("attachments"):
        return "high"
    return risk_of(tool)
