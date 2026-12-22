# Windows UIA helper: stdio/MCP contract

This document specifies the exact process, protocol, and text contract that a Windows UI
Automation (UIA) helper must satisfy so it can replace the macOS `mac-cua` accessibility
bridge without changing the Python client in `prototype/ui_control.py`.

The client is `prototype/ui_control.py` (356 lines). It is wired into the `MacHands`
implementation at `prototype/tools_mac.py:252-256`:

```python
mac_cua = ui_control.find_mac_cua(cfg)                 # tools_mac.py:252
self.ui_bridge = ui_control.UiBridge(mac_cua) if mac_cua else None   # :253
self.ui_tools = ui_control.UI_TOOLS if mac_cua else set()            # :254
if mac_cua:
    register(ui_control.UI_SPECS, untrusted=ui_control.UI_READ)      # :255-256
```

The capability exists only when `find_mac_cua` returns a launch command. So the single
integration point for a Windows helper is: `find_mac_cua` must discover it, and once
launched it must speak the protocol below. Everything else in `ui_control.py` (the MCP
client `McpStdio`, the `UiBridge`, and the `resolve` / `risk` / `check_recipient` /
`_trim_state` safety and parsing logic) is reused unchanged and is therefore the contract.

Scope note: this document pins down the wire contract only. It does not specify the UIA
tree-walking implementation. Everything stated as a requirement is something the unchanged
Python client already assumes today.

---

## 1. Process model

### 1.1 Discovery and launch command

`find_mac_cua(cfg)` (`ui_control.py:93-101`) resolves the launch command from the first of
these that yields a runnable launcher:

| Order | Source | Code |
| --- | --- | --- |
| 1 | `cfg["ui"]["mac_cua"]` (config value) | `ui_control.py:97` |
| 2 | `$VA_MAC_CUA` environment variable | `ui_control.py:97` |
| 3 | Bundled binary `va-mac-cua` next to the frozen server (`sys.executable`'s dir) | `ui_control.py:97, 104-109`; name constant `BUNDLED = "va-mac-cua"` at `:90` |
| 4 | `references/mac-cua` under the repo root | `ui_control.py:97` (`REPO` at `:28`) |

Each candidate is passed through `_launcher(p)` (`ui_control.py:112-120`), which accepts
exactly two shapes:

```python
if (p / "main.py").is_file() and (p / ".venv" / "bin" / "python").exists():   # :116
    return [str(p / ".venv" / "bin" / "python"), str(p / "main.py")]          # :117
if p.is_file() and os.access(p, os.X_OK):                                     # :118
    return [str(p)]                                                           # :119
```

- Shape A, a source checkout: a directory containing `main.py` and `.venv/bin/python`.
- Shape B, a single executable file that is marked executable.

Hard consequence for Windows (see also the ambiguity note in section 7): the Shape A path
`.venv/bin/python` is POSIX-only; on Windows the interpreter lives at
`.venv\Scripts\python.exe`. To be discovered by the **unchanged** `_launcher`, the Windows
helper must present as **Shape B: a single executable file** (for example a self-contained
`va-mac-cua.exe`), reachable through one of the four discovery sources above. `os.access(p,
os.X_OK)` is satisfied by any existing regular file on Windows, so a `.exe` qualifies.

### 1.2 Spawn parameters

`McpStdio.__init__` (`ui_control.py:134-143`) launches the command with
`subprocess.Popen`:

```python
self.p = subprocess.Popen(argv, cwd=str(cwd),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=self._err, text=True, bufsize=1, env=_child_env())  # :137-138
```

| Parameter | Value | Code |
| --- | --- | --- |
| argv | the `find_mac_cua` launch command | `ui_control.py:191-192, 198` |
| cwd | `Path(self.argv[-1]).parent`, i.e. the directory of the last argv element (the executable, or `main.py`) | `ui_control.py:198` |
| stdin | `PIPE` (client writes requests here) | `ui_control.py:137` |
| stdout | `PIPE` (client reads responses here) | `ui_control.py:137` |
| stderr | appended to `LOG_DIR/mac-cua.log` | `ui_control.py:136, 138` |
| text mode | `text=True`, `bufsize=1` (line-buffered text) | `ui_control.py:138` |
| env | `_child_env()` | `ui_control.py:138` |

`_child_env()` (`ui_control.py:123-128`) is `dict(os.environ, MAC_CUA_SCREENSHOTS="0",
PYINSTALLER_RESET_ENVIRONMENT="1")`. Both extra variables are mac-cua / PyInstaller
specific. The Windows helper is not required to honor them, but must tolerate their
presence. The intent of `MAC_CUA_SCREENSHOTS=0` is "text-only, no screenshots"; the Windows
helper must behave the same way, because the client only ever reads text content (section
2.3) and never sends or expects image content.

The helper is started lazily on first use and restarted automatically if it dies, by
`UiBridge._get` (`ui_control.py:196-199`). The helper must therefore be safe to start, stop,
and start again within one client session.

### 1.3 Shutdown

`McpStdio.close` (`ui_control.py:179-185`) calls `self.p.terminate()` then `wait(3)`. The
helper must exit cleanly on terminate within 3 seconds, or it is left behind.

### 1.4 Wire framing: newline-delimited JSON-RPC 2.0 over stdio

This is MCP over stdio, framed as **one JSON-RPC 2.0 object per line**. There is no
Content-Length header framing.

Sending (`_send`, `ui_control.py:148-151`):

```python
self.p.stdin.write(json.dumps(msg) + "\n")   # :150
self.p.stdin.flush()                          # :151
```

Receiving (`request`, `ui_control.py:153-177`): the client uses `select.select` with a
timeout, then `self.p.stdout.readline()`.

Hard framing requirements on the helper's stdout:

1. **Every JSON-RPC message the helper emits must be a single line** (one `\n`-terminated
   line, no embedded newlines). The client reads with `readline()` and then `json.loads`
   on that one line (`ui_control.py:163, 167`). Pretty-printed or multi-line JSON will not
   parse. Do not pretty-print.
2. **A line that does not parse as JSON is silently skipped** (`except ValueError:
   continue`, `ui_control.py:168-169`). Stray diagnostic text on stdout is tolerated but
   wasteful; send all logging to stderr, which is captured in `mac-cua.log`.
3. stdout must be flushed per message so the client's `readline` returns promptly.

### 1.5 Handshake

On construction the client performs the MCP initialize handshake
(`ui_control.py:141-143`):

```python
self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                            "clientInfo": {"name": "voice-agent", "version": "0.1"}}, timeout=30)
self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
```

- The helper must answer `initialize` with a non-error JSON-RPC result within 30 seconds.
  The client discards the result body (it only checks that it is not an error), so any
  spec-valid initialize result is acceptable. Declaring `tools` capability and a
  `serverInfo` is good MCP hygiene but is not read by the client.
- After the result, the client sends the `notifications/initialized` notification (no id,
  no response expected).

### 1.6 Request / response correlation and inbound requests

`request` (`ui_control.py:153-177`) assigns a monotonically increasing integer id per call
(`self._id += 1`, `:155-156`) and sends:

```json
{"jsonrpc": "2.0", "id": <rid>, "method": "<method>", "params": {...}}
```

Then it loops reading lines and applies these rules:

| Condition | Client behavior | Code |
| --- | --- | --- |
| `select` times out before a line arrives | raises `ToolError("The app didn't answer in time.")` | `:160-162` |
| EOF (empty read) | raises `ToolError("App control stopped unexpectedly.")` | `:163-165` |
| line is not JSON | skipped, keep reading | `:166-169` |
| message has both `method` and `id` (a server to client request, e.g. `ping`, elicitation) | client auto-replies `{"jsonrpc":"2.0","id":<that id>,"result":{}}` and keeps reading | `:170-172` |
| message `id` != the pending request id | skipped | `:173-174` |
| message has `error` | raises `ToolError(error.message or error)` | `:175-176` |
| otherwise | returns `msg.get("result") or {}` | `:177` |

Consequences for the helper:

- The helper **may** issue its own JSON-RPC requests to the client (for example MCP `ping`
  or `elicitation/create`), but the client answers every such request with an empty
  `result: {}`. The helper must not depend on a meaningful elicitation answer; there is no
  interactive user channel through this client.
- The client processes one request at a time under a lock (`self._lock`,
  `ui_control.py:140, 154`). It does not pipeline. The helper may respond strictly in order.
- An error response should carry a human-readable `error.message`; it becomes the user- and
  model-visible `ToolError` text.

---

## 2. Tools

### 2.1 Invocation

Tool calls are MCP `tools/call` requests (`UiBridge.call`, `ui_control.py:201-212`):

```python
result = self._get().request("tools/call", {"name": tool, "arguments": args}, timeout=60)  # :205
```

The helper must implement these eight tool names (the set `UI_TOOLS`, `ui_control.py:78`,
from `UI_SPECS` at `:37-77`):

```
list_apps  get_app_state  click  type_text  press_key  set_value  scroll  perform_secondary_action
```

Read-only tools are `UI_READ = {"list_apps", "get_app_state"}` (`ui_control.py:79`). The
client never calls `tools/list`; the tool set is hard-coded. Implementing `tools/list` is
optional and unused.

### 2.2 Arguments as the helper receives them

The client rewrites arguments before sending via `resolve(args, last_state)`
(`ui_control.py:201-204, 253-285`). The important transform: a human-facing `element`
(visible name) is resolved against the app's last `get_app_state` and **replaced** by
`element_index` (a string). The helper therefore receives `element_index`, never `element`:

```python
out = {k: v for k, v in args.items() if k != "element"}   # :258
...
out["element_index"] = best[0][1]                          # :284
```

`element_index` is a **string** holding the element number (schema `_IDX`,
`ui_control.py:33`; the value is a regex capture group, a decimal string). All other args
pass through unchanged, including `to` (used client-side for recipient safety, see section
4; the helper may ignore it). Per-tool argument shapes (from `UI_SPECS`,
`ui_control.py:37-77`):

| Tool | Arguments the helper receives | Required | Source |
| --- | --- | --- | --- |
| `list_apps` | (none) | - | `:38-40` |
| `get_app_state` | `app` (string), `window_id` (int, optional) | `app` | `:41-45` |
| `click` | `app`, `window_id?`, `element_index?` (string), `to?` (string), `click_count?` (int, 2 = double-click) | `app` | `:46-50` |
| `type_text` | `app`, `window_id?`, `text` (string), `element_index?` | `app`, `text` | `:51-55` |
| `press_key` | `app`, `window_id?`, `key` (string, e.g. `Return`, `Tab`, `Escape`, `cmd+f`), `element_index?`, `to?` | `app`, `key` | `:56-60` |
| `set_value` | `app`, `window_id?`, `element_index?`, `value` (string) | `app`, `value` | `:61-65` |
| `scroll` | `app`, `window_id?`, `element_index?`, `direction` (`up`/`down`/`left`/`right`), `pages?` (int) | `app`, `direction` | `:66-71` |
| `perform_secondary_action` | `app`, `window_id?`, `element_index?`, `action` (string, e.g. `Open`, `Expand`, `Raise`) | `app`, `action` | `:72-76` |

Notes:
- `app` is a free-text app name "as list_apps or the user says it" (`_APP`,
  `ui_control.py:31`). The helper owns name matching to a running process/window.
- `window_id` is whatever the helper reported in `list_apps` / `get_app_state`; it is opaque
  to the client and must round-trip.
- For `type_text` / `press_key` with no `element_index`, the action targets the focused
  element (`_IDX` description and tool text, `ui_control.py:33, 52`).
- `key` on Windows: the client's descriptions use macOS modifiers (`cmd+f` etc.). The helper
  defines its own key syntax; but note the safety gate `RISKY_KEYS` (section 4) pattern-
  matches on `cmd|command|super|ctrl` plus `return|enter|kp_enter`, so a helper that emits
  or accepts Windows-style `ctrl+...` strings still trips the gate where intended.

### 2.3 Output shape the client parses

For every tool, the client reads the standard MCP result and concatenates the text content
(`UiBridge.call`, `ui_control.py:206-208`):

```python
text = "".join(c.get("text", "") for c in result.get("content", [])
               if c.get("type") == "text").strip()   # :206
if result.get("isError"):
    raise ToolError(text or f"{tool} failed")         # :207-208
```

So the response result object must look like:

```json
{"content": [{"type": "text", "text": "...helper output..."}], "isError": false}
```

- Only `content` items with `"type": "type"` equal to `"text"` are read; non-text content
  (images) is ignored. The helper must return its answer as text.
- `isError: true` converts the text into a `ToolError` shown to the user and model. Use it
  for "app not found", "element N no longer exists", "timed out internally", etc.
- For action tools (everything except `UI_READ`), an empty string is fine; the caller
  substitutes `"Done."` (`tools_mac.py:263`). A short confirmation string is also fine.
- For `list_apps` and `get_app_state`, the text is wrapped by the caller in `<data>...
  </data>` and handed to the model as untrusted data (`tools_mac.py:263`).

`list_apps` output is **not** regex-parsed; it is free-form text read by the model. It must
enumerate running apps and their windows with the `window_id` values that can later be
passed back as `window_id`. `get_app_state` output **is** regex-parsed and must follow
section 3 exactly.

---

## 3. The `<app_state>` text format

`get_app_state` output is post-processed by `_trim_state` (`ui_control.py:223-229`) and then
parsed by `resolve`, `risk`, `element_label`, and `open_conversation`. The grammar below is
what those regexes require.

### 3.1 Framing

`_trim_state` (`ui_control.py:223-229`):

```python
m = re.search(r"<app_state>(.*?)(?:</app_state>|$)", text, re.S)   # :225
body = "\n".join(_compact(line) for line in (m.group(1) if m else text).strip().splitlines())  # :226
if len(body) > MAX_STATE_CHARS:                                    # :227
    body = body[:MAX_STATE_CHARS].rsplit("\n", 1)[0] + "\n... (more below: scroll to see it)"  # :228
```

- The tree must be wrapped in `<app_state>` ... `</app_state>`. The closing tag is optional
  (end-of-string also terminates), but emit it. Text outside the tags is discarded.
- `MAX_STATE_CHARS = 12000` (`ui_control.py:29`, about 3k tokens). Longer trees are
  truncated at a line boundary with a "more below" marker. The helper should keep a single
  window's tree within this budget where practical (prune offscreen or redundant subtrees),
  because content past 12000 characters is dropped before the model ever sees it.

### 3.2 Line grammar

Every actionable element is **one line**. Lines are matched by:

```python
_LINE = re.compile(r"^\s*(\d+) (.+)$", re.M)   # ui_control.py:248
```

So each element line is:

```
<indentation><ELEMENT_NUMBER><single space><rest-of-line>
```

- Leading whitespace (`^\s*`) is allowed and is how tree depth is conveyed. Indentation is
  not otherwise parsed; it is free.
- `ELEMENT_NUMBER` is a decimal integer, unique within the snapshot. This is the
  `element_index` the client sends back.
- Exactly one space separates the number from the rest.

The "rest-of-line" begins with a control-type (role) token. `resolve` strips the role with:

```python
_ROLE = re.compile(r"^(?:standard window|button|text field|text area|text|row|cell|link"
                   r"|checkbox|menu item|menu button|tab|image|pop up button|radio button"
                   r"|static text|combo box|search field|slider)(?: \([^)]*\))?\s*", re.I)  # :249-250
```

So the role must be **one of that exact set**, optionally followed by a parenthesized
subtype like ` (AXButton)`. A role token outside this set will not be stripped, and the
element's name will not match cleanly in `resolve` (name lookup by visible name will fail,
forcing the model to use raw numbers). Map every Windows UIA `ControlType` onto one of these
tokens.

### 3.3 Segment labels and compaction

The raw line uses labeled segments that `_compact` (`ui_control.py:232-239`) rewrites:

```python
line = re.sub(r", (?:ID|Help): [^,]*(?=,|$)", "", line)                  # :235  (drop ID/Help)
line = re.sub(r"Description: ([^,]*), Value: ", r"\1: ", line)           # :236  (name + value -> "name: value")
line = re.sub(r"(\b(?:button|text|row|cell|link|checkbox|menu item|tab"  # :237-238
              r"|image|text field|pop up button|radio button)"
              r"(?: \([^)]*\))?) Description: ", r"\1 ", line)            # (drop "Description:" after a role)
```

Therefore the raw segment vocabulary the helper must use is exactly:

| Segment | Raw form | Meaning | After compaction |
| --- | --- | --- | --- |
| Name | `Description: <name>` | the element's visible/accessible name | `<name>` (for the roles in the `_compact` list), or `name: value` when a Value follows |
| Value | `, Value: <value>` | current value (field text, slider, checkbox state) | joined as `<name>: <value>` |
| ID | `, ID: <id>` | internal id | removed |
| Help | `, Help: <text>` | help/tooltip text | removed |
| Secondary actions | `, Secondary Actions: <a>, <b>` | actions for `perform_secondary_action` | retained in state; stripped during name matching (`resolve`, `:268`) and in `describe` (`:349`) |

The comment at `ui_control.py:233-234` gives the canonical example:
`'button Description: 7, ID: Seven'` compacts to `'button 7'`. In a full line that is
`12 button Description: 7, ID: Seven` -> `12 button 7`.

Key point: the human-visible name goes in **`Description:`**, not bare. The helper must put
each control's accessible Name into the `Description:` segment, its value (if any) into
`Value:`, and its available secondary actions into `Secondary Actions:`.

### 3.4 Conforming example

Raw output the helper writes (one window of a chat app):

```
<app_state>
standard window Description: Chat - Acme Team
  1 static text Description: Messages in chat with Priya Nair
  2 text Description: See you at 3pm
  3 button Description: Attach, ID: btn_attach, Help: Add a file
  4 text field Description: Message, Value: Running five minutes late
  5 button Description: Send, ID: btn_send, Secondary Actions: Send Later
</app_state>
```

After `_trim_state` / `_compact` the client holds (and the model sees):

```
standard window Chat - Acme Team
  1 static text Messages in chat with Priya Nair
  2 text See you at 3pm
  3 button Attach
  4 text field Message: Running five minutes late
  5 button Send, Secondary Actions: Send Later
```

Against that compacted state:
- `resolve({"element":"Send"})` strips the role, strips `Secondary Actions: ...`, matches
  `send`, and returns `element_index = "5"` (`ui_control.py:266-284`).
- `element_label(state, "5")` returns `button Send, Secondary Actions: Send Later`
  (`ui_control.py:242-245`).

### 3.5 Element-number stability (hard requirement)

The client caches an app's last `get_app_state` text (`UiBridge.last_state`,
`ui_control.py:194, 211`) and later resolves a name to a number against that cached snapshot
(`resolve`, `ui_control.py:261-284`), then sends that number as `element_index`. For
high-risk actions the client additionally re-reads the app immediately before acting
(`ui_describe`, `tools_mac.py:273`). Both paths require that **an element number refers to
the same element** from the snapshot it was read in through the subsequent action call. The
helper must therefore assign element numbers deterministically for a given window state and
keep a number pointing at the same element between a `get_app_state` and the action calls
that follow it (at least until the next `get_app_state` for that app). Nondeterministic or
churning numbering silently misdirects clicks.

---

## 4. Safety-critical label requirements

Two client-side guards read element labels out of the `<app_state>` tree. They only work if
the helper's labels are accurate. If UIA returns thin or generic names, the guards weaken
silently, which defeats the confirm-before-irreversible promise.

### 4.1 Risky-action gate: `risk()`

`risk` (`ui_control.py:288-304`) decides whether an action runs straight away (`low`) or
requires a confirmation card (`high`):

```python
if tool == "press_key":
    return "high" if RISKY_KEYS.search(str(args.get("key", "")).strip()) else "low"   # :296-297
label = element_label(last_state.get(_key(args.get("app")), ""), args.get("element_index", ""))  # :298
words = " ".join([label, str(args.get("action", "")),
                  str(args.get("value", "")) if tool == "set_value" else ""])          # :299
if tool in ("click", "perform_secondary_action", "set_value") and RISKY.search(words): # :300
    return "high"
if tool == "click" and args.get("element_index") and not label:                        # :302
    return "high"   # an element we never saw: cannot tell what it does
```

It reads the **element's label line** (`element_label`, `ui_control.py:242-245`, which pulls
the line for that number out of the cached state) plus the `action` and `value` args, and
runs the `RISKY` word regex over them:

```python
RISKY = re.compile(
    r"\b(send|delete|remove|trash|erase|pay|buy|purchase|order|checkout|check out|submit"
    r"|post|publish|tweet|reply all|share|transfer|sign out|log out|logout|uninstall|install"
    r"|discard|empty|reset|unsubscribe|decline|accept|call|merge|deploy|force|format|wipe"
    r"|cancel subscription|confirm)\b", re.I)                                            # :83-86
RISKY_KEYS = re.compile(
    r"^(?:return|enter|kp_enter)$"
    r"|(?:cmd|command|super|ctrl)\+(?:shift\+)?(?:delete|backspace|q|w|return|enter)$", re.I)  # :87
```

Hard requirement: **a control whose action is irreversible must carry its real action word
in `Description:`.** A Send button must be named `Send`, a Delete button `Delete`, and so on.
If the Windows helper labels such a control generically (for example `button` with an empty
or opaque Name, which is common for Win32-custom, icon-only, or accessibility-poor UIs), the
`RISKY` regex finds nothing and the action runs **without a confirmation card**. There is one
backstop and it is narrow: `click` with an `element_index` that has **no label at all** in
the cached state is forced to `high` (`ui_control.py:302-303`). But a control that is present
with a wrong-but-nonempty generic name (for example `button`) is not caught by that backstop
and will be treated as low risk. The helper must give every actionable control an accurate,
human-meaningful Name.

### 4.2 Wrong-recipient gate: `check_recipient()`

Before any confirmed send or call, `ui_describe` (`tools_mac.py:268-276`) re-reads the app
and calls `check_recipient`, which reads the open conversation's name **from the tree, never
from the model** (`ui_control.py:331-339`):

```python
def check_recipient(tool, args, fresh_state):
    convo = open_conversation(fresh_state)                       # :334
    to = _norm(str(args.get("to") or ""))                        # :335
    if to and convo and not any(to in _norm(c) or _norm(c) in to for c in convo):  # :336
        raise ToolError(f"The open conversation is {', '.join(convo)}, not {args.get('to')}. ...")  # :337-338
```

`open_conversation` (`ui_control.py:313-324`) scans lines, skips list rows / cells / buttons
unless they are `selected` or a `container`, and extracts the recipient with:

```python
_CONVO = re.compile(r"\b(?:messages in chat with|chat with|conversation with|messages with"
                    r"|message to|call with|direct message with|dm with|to:)\s+(.+?)(?:,|$)", re.I)  # :309-310
```

Hard requirement: for any app the agent can send into, the helper's tree must expose the
open conversation's recipient in a line whose text matches one of those phrasings, for
example `static text Description: Messages in chat with Priya Nair`. If the Windows UIA tree
names the chat header differently (likely: different apps phrase it differently), the
`_CONVO` regex returns nothing, `convo` is empty, and the wrong-recipient check is skipped
entirely (the `if to and convo` guard, `:336`). The confirmation card then reports "I can't
tell which conversation is open" (`tools_mac.py:275`) rather than refusing a misdirected
send. Accurate, phrasing-compatible conversation headers are required for the recipient guard
to function.

### 4.3 Summary of safety-critical fields

| Guard | Reads | From | Needs |
| --- | --- | --- | --- |
| `risk()` click/secondary/set_value | element's label line (name), `action`, `value` | cached `last_state` (`element_label`) | real action word in `Description:` |
| `risk()` press_key | `key` arg | call args | n/a (matches on key syntax) |
| `risk()` unseen-element backstop | presence of a label for the index | cached `last_state` | numbers refer to seen elements |
| `check_recipient()` | open-conversation name | fresh `get_app_state` | recipient in a `_CONVO`-matching line |

---

## 5. Timeouts and performance

| Operation | Timeout | Code |
| --- | --- | --- |
| `initialize` handshake | 30 s | `ui_control.py:142` |
| every `tools/call` | 60 s | `ui_control.py:205` |
| default `request` | 60 s | `ui_control.py:153` |

The timeout is enforced by `select.select` on the helper's stdout (`ui_control.py:160`). If
no complete response line arrives within the window, the client raises
`ToolError("The app didn't answer in time.")` and the call fails, but the **helper process is
not killed**; it stays attached for the next call. So:

- Every tool call must emit a complete, newline-terminated JSON-RPC response within 60
  seconds, including for high-risk actions where the client issues an **extra**
  `get_app_state` immediately before the action (`tools_mac.py:273`). A slow tree walk that
  is called twice in quick succession still must each finish inside 60 s.
- UIA tree walks can block on unresponsive target apps. The helper must **not hang**: it must
  bound its own tree-walk and foreground-app waits and return an `isError: true` text result
  ("the app is not responding", "window not found") rather than blocking past 60 s. A helper
  that blocks desynchronizes the client (a late response for an abandoned request id is
  skipped, `ui_control.py:173-174`) and strands the session.
- Keep `get_app_state` output under `MAX_STATE_CHARS = 12000` (section 3.1) so useful
  elements are not truncated away.

---

## 6. Conformance checklist

A Windows UIA helper is contract-compliant when all of the following hold. Each maps to a
cited client assumption.

1. **Discoverable as a single executable** through `cfg.ui.mac_cua`, `$VA_MAC_CUA`, a
   bundled `va-mac-cua(.exe)`, or `references/mac-cua`, satisfying `_launcher`'s
   `p.is_file() and os.access(p, os.X_OK)` branch (`ui_control.py:97, 112-120`).
2. **Runs headless/text-only**, tolerating `MAC_CUA_SCREENSHOTS=0` and
   `PYINSTALLER_RESET_ENVIRONMENT=1` in its environment (`ui_control.py:123-128`).
3. **Speaks newline-delimited JSON-RPC 2.0 on stdio**, one single-line message per line,
   stdout flushed per message, logs to stderr only (`ui_control.py:148-151, 163-169`).
4. **Answers `initialize` within 30 s** with a non-error result, then accepts the
   `notifications/initialized` notification (`ui_control.py:141-143`).
5. **Tolerates the client answering any helper-initiated request with `result: {}`** and
   does not rely on elicitation (`ui_control.py:170-172`).
6. **Implements all eight `tools/call` names** (`list_apps`, `get_app_state`, `click`,
   `type_text`, `press_key`, `set_value`, `scroll`, `perform_secondary_action`) accepting
   the argument shapes in section 2.2, including `element_index` as a **string**
   (`ui_control.py:37-78, 258, 284`).
7. **Returns results as MCP text content** `{"content":[{"type":"text","text":...}],
   "isError":bool}`; failures set `isError: true` with a readable message
   (`ui_control.py:206-208`).
8. **`get_app_state` emits the `<app_state>` grammar** of section 3: `<app_state>` wrapper;
   one element per line as `<indent><number> <role>[ (subtype)] Description: <name>[, Value:
   <value>][, ID: ...][, Help: ...][, Secondary Actions: ...]`; roles drawn from the `_ROLE`
   set (`ui_control.py:225, 237-238, 248-250`).
9. **Element numbers are deterministic and stable** for a window state between a
   `get_app_state` and the action calls referencing it (`ui_control.py:194, 211, 261-284`;
   `tools_mac.py:273`).
10. **Every actionable control has an accurate Name in `Description:`**, so that irreversible
    controls (Send, Delete, Pay, ...) carry their action word and trip `RISKY`
    (`ui_control.py:83-86, 298-301`).
11. **The open conversation's recipient appears in a `_CONVO`-matching line** for any
    send/call-capable app, so `check_recipient` can function (`ui_control.py:309-310,
    331-339`).
12. **No tool call blocks past 60 s**; bounded tree walks, errors returned as `isError`
    rather than hangs (`ui_control.py:160-162, 205`).
13. **`list_apps` enumerates apps and windows with round-trippable `window_id` values**;
    `window_id` passed back is honored (`ui_control.py:32, 38-45`).
14. **Exits within 3 s of `terminate()`** and is safe to relaunch mid-session
    (`ui_control.py:179-185, 196-199`).

---

## 7. Known ambiguities not resolvable from the client code alone

- **Raw segment order and separators.** The client's regexes pin the segment *labels*
  (`Description:`, `Value:`, `ID:`, `Help:`, `Secondary Actions:`) and the `Description:,
  Value:` adjacency (`ui_control.py:236`), but the exact raw ordering, spacing, and the full
  content syntax of `Secondary Actions:` are defined by upstream mac-cua, not by anything in
  this repo. Cross-check against mac-cua's own output (upstream
  `https://github.com/hyprcat/mac-cua`, pinned commit; local copy under `references/mac-cua`
  per `ui_control.py:97`) before finalizing the helper's emitter.
- **`list_apps` text layout.** It is free-form (not regex-parsed by the client), so the
  precise human/model-facing format and how `window_id` is presented are a helper design
  choice; only the requirement that `window_id` round-trips is fixed.
- **Role-to-ControlType mapping.** The `_ROLE` set is macOS-accessibility vocabulary. Which
  Windows UIA `ControlType` maps to each token (and what to do with UIA types that have no
  token, e.g. `DataGrid`, `Pane`) is not derivable from this code and must be decided by the
  helper, subject to the constraint that chosen tokens stay within the `_ROLE` set.
- **Key-string syntax for `press_key` on Windows.** Descriptions use macOS modifiers; the
  helper's accepted syntax is its own, but note `RISKY_KEYS` only matches `cmd|command|super|
  ctrl` plus a fixed destructive-key set (`ui_control.py:87`), so Windows `alt+`-based or
  other modifier chords for destructive shortcuts would not trip that gate and may need the
  client regex widened (a client change, out of scope here).
- **`.venv/bin/python` launcher shape is POSIX-only.** The source-checkout launcher branch
  (`ui_control.py:116-117`) cannot match on Windows, so a checkout-style Windows helper is
  not discoverable without changing `_launcher`. This document assumes the single-executable
  shape; if a Python/source Windows helper is wanted instead, `_launcher` must be extended,
  which is a client change outside this contract.
