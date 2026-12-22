"""Use any app through the macOS accessibility tree.

The work is done by mac-cua (Apache-2.0, https://github.com/hyprcat/mac-cua), which runs
as its own process and speaks MCP over stdin/stdout. This module is a small client for it
plus our safety rules. Nothing here names an app: the model reads a window as a numbered
list of its buttons, fields and text, then clicks or types by number.

Safety: reading is free. Acting runs without asking, except when the element's label or
the key says it sends, deletes, pays or similar; those show a confirmation card first.
A web page controls its own labels, so inside a browser pressing a page button always
confirms first (a benign label there proves nothing); links and typing stay quiet.
Text read from a window is untrusted data, like email.
"""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import LOG_DIR
from .platform_api import IS_WINDOWS
from .tools import ToolError

REPO = Path(__file__).resolve().parent.parent
MAX_STATE_CHARS = 12000  # about 3k tokens: enough for a window, small enough for a 4B model

_APP = {"type": "string", "description": "App name, as list_apps or the user says it"}
_WIN = {"type": "integer", "description": "Window id from list_apps or get_app_state (optional)"}
_IDX = {"type": "string", "description": "Element number from the latest get_app_state of that app"}
_NAME = {"type": "string", "description": "Or the element's visible name, like Send, 7 or Search (instead of its number)"}
_TO = {"type": "string", "description": "For a Send, Return in a chat, or Call: the person or chat it goes to, as the user named it"}

UI_SPECS: List[Dict[str, Any]] = [
    {"name": "list_apps", "risk": "read",
     "description": "Running apps and their windows, with window ids and titles.",
     "schema": {"type": "object", "properties": {}}},
    {"name": "get_app_state", "risk": "read",
     "description": "Read an app's window as a numbered list of its buttons, fields, rows and text. Use it to see "
                    "or do anything in an app that has no dedicated tool: call it first, act by element number, "
                    "then call it again to check the result.",
     "schema": {"type": "object", "properties": {"app": _APP, "window_id": _WIN}, "required": ["app"]}},
    {"name": "click", "risk": "low",
     "description": "Click an element of an app, by its visible name (element) or its number from get_app_state.",
     "schema": {"type": "object", "properties": {"app": _APP, "window_id": _WIN, "element": _NAME, "element_index": _IDX, "to": _TO,
                                                 "click_count": {"type": "integer", "description": "2 for double-click"}},
                "required": ["app"]}},
    {"name": "type_text", "risk": "low",
     "description": "Type text into an app. With no element it types where the cursor is (the focused element, which get_app_state names): in a document that is the text, in a spreadsheet the selected cell. Name an element only to type into that field. Press Return afterwards to confirm a spreadsheet cell.",
     "schema": {"type": "object", "properties": {"app": _APP, "window_id": _WIN, "text": {"type": "string"},
                                                 "element": _NAME, "element_index": _IDX},
                "required": ["app", "text"]}},
    {"name": "press_key", "risk": "low",
     "description": "Press a key or shortcut in an app: Return, Tab, Escape, cmd+f, cmd+n, cmd+shift+t.",
     "schema": {"type": "object", "properties": {"app": _APP, "window_id": _WIN, "key": {"type": "string"},
                                                 "element_index": _IDX, "to": _TO},
                "required": ["app", "key"]}},
    {"name": "set_value", "risk": "low",
     "description": "Set a field, slider or checkbox of an app to a value, by element number.",
     "schema": {"type": "object", "properties": {"app": _APP, "window_id": _WIN, "element": _NAME, "element_index": _IDX,
                                                 "value": {"type": "string"}},
                "required": ["app", "value"]}},
    {"name": "scroll", "risk": "low",
     "description": "Scroll an element of an app up or down.",
     "schema": {"type": "object", "properties": {"app": _APP, "window_id": _WIN, "element_index": _IDX,
                                                 "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                                                 "pages": {"type": "integer"}},
                "required": ["app", "direction"]}},
    {"name": "perform_secondary_action", "risk": "low",
     "description": "Run one of an element's listed secondary actions (Open, Expand, Raise...).",
     "schema": {"type": "object", "properties": {"app": _APP, "window_id": _WIN, "element": _NAME, "element_index": _IDX,
                                                 "action": {"type": "string"}},
                "required": ["app", "action"]}},
]
UI_TOOLS = {s["name"] for s in UI_SPECS}
UI_READ = {"list_apps", "get_app_state"}

# Words on a button or menu item that mean the click cannot be taken back. A safety rule,
# not app knowledge: it applies the same way to every app.
RISKY = re.compile(
    r"\b(send|delete|remove|trash|erase|pay|buy|purchase|order|checkout|check out|submit|post|publish|tweet|reply all"
    r"|share|transfer|sign out|log out|logout|uninstall|install|discard|empty|reset|unsubscribe|decline|accept|call"
    r"|merge|deploy|force|format|wipe|cancel subscription|confirm)\b", re.I)
RISKY_KEYS = re.compile(r"^(?:return|enter|kp_enter)$|(?:cmd|command|super|ctrl)\+(?:shift\+)?(?:delete|backspace|q|w|return|enter)$", re.I)

# A web page controls its own accessibility labels, so inside a browser a benign-looking
# label (aria-label="Cancel" on a button that really submits) cannot be trusted to keep a
# click safe the way a native control's OS-provided label can. So in a browser, pressing a
# page button confirms first whatever the label says. Navigation links and typing into
# fields stay quiet, so ordinary browsing is unchanged; native apps are untouched.
BROWSER_TOKENS = ("chrome", "chromium", "safari", "arc", "firefox", "edge", "brave", "opera", "vivaldi", "browser")
_WEB_PRESSABLE = re.compile(r"^(?:button|pop up button|menu button|checkbox|radio button)\b", re.I)


def _is_browser(app: Any) -> bool:
    key = _key(app)
    return any(re.search(r"\b" + t + r"\b", key) for t in BROWSER_TOKENS)


BUNDLED = "va-mac-cua"  # the frozen mac-cua that app/build-mac-cua.sh makes and the app ships
BUNDLED_WIN = "va-uia.exe"  # the frozen UIA bridge the Windows app ships (prototype/helpers/uia)


def find_mac_cua(cfg: Dict[str, Any]) -> Optional[List[str]]:
    """The command that starts the native accessibility bridge.

    On macOS: mac-cua from config ui.mac_cua, else $VA_MAC_CUA, else the va-mac-cua
    binary the app ships next to the frozen server, else the copy under references/.
    A configured path may be a checkout (main.py and .venv) or a binary.

    On Windows: the UIA bridge (va-uia.exe) from config ui.uia or ui.mac_cua, else
    $VA_UIA or $VA_MAC_CUA, else the bundled va-uia.exe next to the frozen server,
    else the build output under prototype/helpers/uia. The bridge speaks the same
    stdio/JSON-RPC MCP contract, so only discovery differs (see docs/windows/uia-contract.md).
    Per that contract the Windows helper must be a single executable (_launcher's
    Shape A .venv/bin/python is POSIX-only), so each candidate points at a .exe."""
    if IS_WINDOWS:
        ui = cfg.get("ui", {})
        candidates: tuple = (
            ui.get("uia"), ui.get("mac_cua"),
            os.environ.get("VA_UIA"), os.environ.get("VA_MAC_CUA"),
            _bundled_win(),
            Path(__file__).resolve().parent / "helpers" / "uia" / BUNDLED_WIN,
            Path(__file__).resolve().parent / "helpers" / "uia" / "bin" / BUNDLED_WIN,
        )
    else:
        candidates = (cfg.get("ui", {}).get("mac_cua"), os.environ.get("VA_MAC_CUA"),
                      _bundled(), REPO / "references" / "mac-cua")
    for p in candidates:
        argv = _launcher(p)
        if argv:
            return argv
    return None


def _bundled_win() -> Optional[Path]:
    """In Parachute.exe the server and va-uia.exe both sit next to the frozen server
    (sys.executable). None outside a frozen build."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent / BUNDLED_WIN


def _bundled() -> Optional[Path]:
    """In Parachute.app the server and va-mac-cua both sit in Contents/MacOS. The server is
    a one-file PyInstaller binary: sys.executable is that file, sys._MEIPASS a temp folder."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent / BUNDLED


def _launcher(p: Any) -> Optional[List[str]]:
    if not p:
        return None
    p = Path(p).expanduser()
    if (p / "main.py").is_file() and (p / ".venv" / "bin" / "python").exists():
        return [str(p / ".venv" / "bin" / "python"), str(p / "main.py")]
    if p.is_file() and os.access(p, os.X_OK):
        return [str(p)]
    return None


def _child_env() -> Dict[str, str]:
    # The local model reads text only, so mac-cua skips screenshots
    # (third_party/mac-cua/patches/0001-skip-screenshots.patch). PYINSTALLER_RESET_ENVIRONMENT
    # makes a frozen va-mac-cua start as its own program rather than as a child of the frozen
    # server, whose bootloader variables it would otherwise inherit.
    return dict(os.environ, MAC_CUA_SCREENSHOTS="0", PYINSTALLER_RESET_ENVIRONMENT="1")


class McpStdio:
    """Minimal MCP client over stdio: newline-delimited JSON-RPC, one request at a time."""

    def __init__(self, argv: List[str], cwd: Path):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self._err = (LOG_DIR / "mac-cua.log").open("a")
        self.p = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=self._err, text=True, bufsize=1, env=_child_env())
        self._id = 0
        self._lock = threading.Lock()
        self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "voice-agent", "version": "0.1"}}, timeout=30)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def alive(self) -> bool:
        return self.p.poll() is None

    def _send(self, msg: Dict[str, Any]) -> None:
        assert self.p.stdin is not None
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()

    def request(self, method: str, params: Dict[str, Any], timeout: float = 60) -> Dict[str, Any]:
        with self._lock:
            self._id += 1
            rid = self._id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            assert self.p.stdout is not None
            while True:
                ready, _, _ = select.select([self.p.stdout], [], [], timeout)
                if not ready:
                    raise ToolError("The app didn't answer in time.")
                line = self.p.stdout.readline()
                if not line:
                    raise ToolError("App control stopped unexpectedly.")
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "method" in msg and "id" in msg:  # a request from the server (ping, elicitation)
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
                    continue
                if msg.get("id") != rid:
                    continue
                if "error" in msg:
                    raise ToolError(str(msg["error"].get("message") or msg["error"]))
                return msg.get("result") or {}

    def close(self) -> None:
        try:
            self.p.terminate()
            self.p.wait(3)
        except Exception:
            pass
        self._err.close()


class UiBridge:
    """Starts mac-cua on first use, restarts it if it died, remembers each app's last state."""

    def __init__(self, argv: List[str]):
        self.argv = argv  # from find_mac_cua
        self._client: Optional[McpStdio] = None
        self.last_state: Dict[str, str] = {}

    def _get(self) -> McpStdio:
        if self._client is None or not self._client.alive():
            self._client = McpStdio(self.argv, Path(self.argv[-1]).parent)
        return self._client

    def call(self, tool: str, args: Dict[str, Any]) -> str:
        if tool not in UI_TOOLS:
            raise ToolError(f"unknown app tool {tool}")
        args = resolve(args, self.last_state)
        result = self._get().request("tools/call", {"name": tool, "arguments": args}, timeout=60)
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text").strip()
        if result.get("isError"):
            raise ToolError(text or f"{tool} failed")
        if tool == "get_app_state":
            text = _trim_state(text)
            self.last_state[_key(args.get("app"))] = text
        return text

    def close(self) -> None:
        if self._client:
            self._client.close()


def _key(app: Any) -> str:
    return str(app or "").strip().lower()


def _trim_state(text: str) -> str:
    """Keep the tree itself; drop the framing and cut long windows at a line boundary."""
    m = re.search(r"<app_state>(.*?)(?:</app_state>|$)", text, re.S)
    body = "\n".join(_compact(line) for line in (m.group(1) if m else text).strip().splitlines())
    if len(body) > MAX_STATE_CHARS:
        body = body[:MAX_STATE_CHARS].rsplit("\n", 1)[0] + "\n... (more below: scroll to see it)"
    return body


def _compact(line: str) -> str:
    """'button Description: 7, ID: Seven' -> 'button 7': internal ids and help text only cost a
    small model tokens and attention. What a person would read stays."""
    line = re.sub(r", (?:ID|Help): [^,]*(?=,|$)", "", line)
    line = re.sub(r"Description: ([^,]*), Value: ", r"\1: ", line)
    line = re.sub(r"(\b(?:button|text|row|cell|link|checkbox|menu item|tab|image|text field|pop up button|radio button)"
                  r"(?: \([^)]*\))?) Description: ", r"\1 ", line)
    return line


def element_label(state: str, index: Any) -> str:
    """The tree line for one element number, without its indentation."""
    m = re.search(r"^\s*" + re.escape(str(index).strip()) + r" (.+)$", state or "", re.M)
    return m.group(1).strip() if m else ""


_LINE = re.compile(r"^\s*(\d+) (.+)$", re.M)
_ROLE = re.compile(r"^(?:standard window|button|text field|text area|text|row|cell|link|checkbox|menu item|menu button|tab"
                   r"|image|pop up button|radio button|static text|combo box|search field|slider)(?: \([^)]*\))?\s*", re.I)


def resolve(args: Dict[str, Any], last_state: Dict[str, str]) -> Dict[str, Any]:
    """Turn "element": "Send" into the element number from the app's latest screen.
    Exact names beat partial ones and buttons beat other roles. Several equal matches is
    an error that lists them, so the model can pick by number."""
    name = str(args.get("element") or "").strip()
    out = {k: v for k, v in args.items() if k != "element"}
    if not name or out.get("element_index"):
        return out
    state = last_state.get(_key(args.get("app")), "")
    if not state:
        raise ToolError(f"Call get_app_state for {args.get('app') or 'the app'} first.")
    want = name.lower().strip(" '\"")
    scored = []
    for m in _LINE.finditer(state):
        idx, line = m.group(1), m.group(2)
        text = re.sub(r",? ?Secondary Actions: .*$", "", _ROLE.sub("", line)).strip().strip("'\"").lower()
        if text == want or text.endswith(": " + want) or text.startswith(want + ":"):
            score = 2
        elif re.search(r"(?<!\w)" + re.escape(want) + r"(?!\w)", text):
            score = 1
        else:
            continue
        scored.append((score + (0.5 if line.lower().startswith("button") else 0), idx, line))
    if not scored:
        raise ToolError(f"No element named '{name}' in {args.get('app')}. Pick a name from the latest get_app_state; "
                        f"to enter text or a number, use type_text.")
    scored.sort(key=lambda s: -s[0])
    best = [s for s in scored if s[0] == scored[0][0]]
    if len(best) > 1:
        raise ToolError(f"Several elements match '{name}': " + "; ".join(f"{i} {l[:60]}" for _, i, l in best[:6])
                        + ". Use element_index.")
    out["element_index"] = best[0][1]
    return out


def risk(tool: str, args: Dict[str, Any], last_state: Dict[str, str]) -> str:
    """Escalate an action to "high" (ask first) when it looks irreversible."""
    try:
        args = resolve(args, last_state)
    except ToolError:
        return "low"  # nothing to act on: the call fails and the model hears why
    if tool in UI_READ:
        return "read"
    if tool == "press_key":
        return "high" if RISKY_KEYS.search(str(args.get("key", "")).strip()) else "low"
    label = element_label(last_state.get(_key(args.get("app")), ""), args.get("element_index", ""))
    words = " ".join([label, str(args.get("action", "")), str(args.get("value", "")) if tool == "set_value" else ""])
    if tool in ("click", "perform_secondary_action", "set_value") and RISKY.search(words):
        return "high"
    if tool in ("click", "perform_secondary_action") and _is_browser(args.get("app")) and _WEB_PRESSABLE.match(label):
        return "high"  # a page button: its label is page-controlled, so confirm regardless
    if tool == "click" and args.get("element_index") and not label:
        return "high"  # an element we never saw: cannot tell what it does
    return "low"


# How apps label the open conversation: "Messages in chat with X", "Conversation with X",
# "Message #general", "Chat with X". Read from the screen, never from the model.
_CONVO = re.compile(r"\b(?:messages in chat with|chat with|conversation with|messages with|message to|call with"
                    r"|direct message with|dm with|to:)\s+(.+?)(?:,|$)", re.I)


def open_conversation(state: str) -> List[str]:
    """Names of the conversation the window shows, from labels like "Messages in chat with X"."""
    found: List[str] = []
    for line in (state or "").splitlines():
        if re.search(r"\b(?:row|cell|button)\b", line) and "selected" not in line and "container" not in line:
            continue  # a chat list entry or a menu, not the open conversation
        m = _CONVO.search(line)
        if m:
            name = m.group(1).strip(" \u200e\u202a\u202c.")
            if name and name not in found:
                found.append(name)
    return found


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower().replace("\u200e", "")).strip()


def check_recipient(tool: str, args: Dict[str, Any], fresh_state: str) -> str:
    """For a send or call: the open conversation as read from the screen. Raises when it is
    clearly someone else than the person the model says it is for."""
    convo = open_conversation(fresh_state)
    to = _norm(str(args.get("to") or ""))
    if to and convo and not any(to in _norm(c) or _norm(c) in to for c in convo):
        raise ToolError(f"The open conversation is {', '.join(convo)}, not {args.get('to')}. "
                        f"Open {args.get('to')}'s chat first (use the app's search), check it, then send.")
    return ", ".join(convo)


def describe(tool: str, args: Dict[str, Any], last_state: Dict[str, str]) -> str:
    try:
        args = resolve(args, last_state)
    except ToolError:
        pass
    app = str(args.get("app") or "the app")
    label = element_label(last_state.get(_key(args.get("app")), ""), args.get("element_index", ""))
    what = re.sub(r",? ?(?:ID|Secondary Actions): .*$", "", label)[:80] or f"element {args.get('element_index', '?')}"
    if tool == "press_key":
        return f"Press {args.get('key')} in {app}"
    if tool == "perform_secondary_action":
        return f"{args.get('action')} \u201c{what}\u201d in {app}"
    if tool == "set_value":
        return f"Set \u201c{what}\u201d to \u201c{args.get('value')}\u201d in {app}"
    return f"Click \u201c{what}\u201d in {app}"
