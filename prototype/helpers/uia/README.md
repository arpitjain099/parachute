# va-uia: Windows UI Automation control helper for Parachute

`va-uia.exe` is the Windows replacement for the macOS `mac-cua` accessibility bridge. It
speaks the exact newline delimited JSON-RPC 2.0 / MCP stdio protocol that
`prototype/ui_control.py` already drives, so it drops in with **no changes to
`ui_control.py`**. All of the client side logic (the `McpStdio` transport, `UiBridge`, and
the `resolve` / `risk` / `check_recipient` / `_trim_state` safety and parsing code) is reused
unchanged, which is why the wire format and the `<app_state>` text grammar are a hard
contract. The contract is written up in `docs/windows/uia-contract.md`; this helper
implements it.

## What it is

A self contained, single file, headless win-x64 console process. It reads JSON-RPC requests
from stdin one line at a time, drives the target app through the UI Automation client API
(`System.Windows.Automation`), and writes one JSON-RPC response line per request to stdout.
It never shows a window and never takes a screenshot.

Files:

| File | Role |
| --- | --- |
| `Uia.csproj` | net8.0-windows project, publishes `va-uia.exe` (self contained, single file, win-x64). |
| `Program.cs` | stdio transport, JSON-RPC dispatch, MCP handshake, 55 s per call budget. |
| `ToolArgs.cs` | defensive typed access to tool arguments (`element_index` arrives as a string). |
| `UiaBridge.cs` | the eight tools, app and window resolution, UIA pattern to action mapping. |
| `UiaTree.cs` | the subtree walk and the `<app_state>` line emitter (the safety critical part). |
| `Input.cs` | keyboard and mouse synthesis via Win32 `SendInput`, foreground handling. |

## Build

Run on a real Windows machine with the .NET 8 SDK installed. From this directory:

```
dotnet publish -c Release -r win-x64
```

The output is `bin\Release\net8.0-windows\win-x64\publish\va-uia.exe`.

Notes:

- The project sets `UseWPF=true` only to pull in the managed UI Automation client assemblies
  (`UIAutomationClient.dll`, `UIAutomationTypes.dll`) and `System.Windows.Point`
  (`WindowsBase.dll`), which ship with the Windows Desktop reference pack. No WPF UI is
  rendered.
- `SelfContained` plus `PublishSingleFile` means the target box needs no .NET runtime
  installed. The first launch extracts native libraries to a temp folder, which is fine for
  the lazy start model (`UiBridge._get`, `ui_control.py:196-199`).
- Do **not** run `dotnet restore` or `dotnet build` from the mac workspace used to author
  this. The win-x64 runtime pack is large and the authoring disk is nearly full. Source only
  is checked in here on purpose; building happens on Windows.

## How `ui_control.py` discovers it

`find_mac_cua(cfg)` (`ui_control.py:93-101`) tries four sources in order and passes each
through `_launcher` (`ui_control.py:112-120`). On Windows the source checkout branch cannot
match, because it looks for `.venv/bin/python`, which is POSIX only. The only branch that
matches on Windows is Shape B: `p.is_file() and os.access(p, os.X_OK)`, which any existing
`.exe` satisfies. So `va-uia.exe` must be presented as a single executable file through one
of these:

1. **`cfg["ui"]["mac_cua"]`**: set the config value to the absolute path of `va-uia.exe`.
   This is the recommended wiring.
2. **`$VA_MAC_CUA`**: set the environment variable to the absolute path of `va-uia.exe`.
3. **Bundled binary** next to the frozen server (`sys.executable`'s directory), named exactly
   `va-mac-cua` (constant `BUNDLED`, `ui_control.py:90`). This name has no `.exe` suffix, so
   to use this path on Windows you must ship the file as `va-mac-cua.exe` **and** the frozen
   server's `_bundled()` currently builds the path without `.exe`
   (`ui_control.py:104-109`). That means bundled discovery does not work on Windows without a
   one line change to append `.exe` in `_bundled()`. Until that change lands, use option 1 or
   2. (That is a client change and is deliberately out of scope for this helper.)
4. **`references/mac-cua`** under the repo root: this path is a directory in the repo, so it
   cannot be the exe. Not usable for Windows.

The client launches the command with `cwd` set to the directory of the executable
(`ui_control.py:198`), so keep `va-uia.exe` in a directory it can run from. The child env
carries `MAC_CUA_SCREENSHOTS=0` and `PYINSTALLER_RESET_ENVIRONMENT=1`
(`ui_control.py:123-128`); the helper tolerates both and takes no screenshots regardless.

Quick wiring example (PowerShell), pointing config or env at a built exe:

```
$env:VA_MAC_CUA = "C:\Parachute\va-uia.exe"
```

## The protocol, briefly

- Newline delimited JSON-RPC 2.0 over stdio. One single line object per line, stdout flushed
  per message, all logging to stderr (captured by the client in `LOG_DIR/mac-cua.log`).
- `initialize` is answered within 30 s with `protocolVersion: "2025-06-18"`; the following
  `notifications/initialized` is accepted silently. Any inbound request the helper does not
  recognise but that carries an id still gets a reply, so the client never blocks.
- Every `tools/call` returns inside the client's 60 s window. Each call runs on a worker
  thread with a 55 s budget; if a tree walk or a wedged app overruns, the helper returns
  `isError` text rather than hanging.
- Results use the MCP content shape the client concatenates:
  `{"content":[{"type":"text","text":...}], "isError":bool}`.

## The eight tools

`list_apps`, `get_app_state`, `click`, `type_text`, `press_key`, `set_value`, `scroll`,
`perform_secondary_action`. Argument shapes are exactly those in `ui_control.py` UI_SPECS
(`:37-77`), including `element_index` as a **string**. The client resolves a visible name to
`element_index` before sending, so actions arrive with `element_index`, never `element`.

UIA pattern to action mapping:

| Tool | Mapping |
| --- | --- |
| `click` | `InvokePattern`, else `TogglePattern`, else `SelectionItemPattern.Select`, else a real mouse click at the clickable point. `click_count: 2` double clicks. |
| `set_value` | `ValuePattern.SetValue`; `RangeValuePattern` for sliders; `TogglePattern` stepped to match on/off for checkboxes. |
| `type_text` | focuses the element (or types at the cursor when no element), then synthesizes Unicode keystrokes. Does not replace existing text. |
| `press_key` | key synthesis via `SendInput`. Modifiers join with `+`, key last. `cmd`/`command` map to Ctrl (macOS convention). |
| `scroll` | `ScrollPattern` on the element or its nearest scrollable ancestor; `pages` repeats a large increment. |
| `perform_secondary_action` | `Expand`/`Collapse` (`ExpandCollapsePattern`), `Select` (`SelectionItemPattern`), `Toggle`, `Invoke`, `Raise`/`Activate`/`Focus` (foreground the window), `Open`/`Menu`/`Context` (right click context menu), else a matching `LegacyIAccessible` default action. |

## The `<app_state>` grammar

`get_app_state` emits the tree wrapped in `<app_state>` ... `</app_state>`. Each actionable
element is one line:

```
<indent><number> <role>[ (states)] Description: <name>[, Value: <value>][, ID: <id>][, Help: <help>][, Secondary Actions: <a>, <b>]
```

- `<role>` is one of the `_ROLE` tokens only (`ui_control.py:249-250`); UIA `ControlType`
  values are mapped onto them in `UiaTree.RoleToken`. Tokens outside that set would not strip
  cleanly and would break name matching.
- The accessible **name goes in `Description:`**, the value in `Value:`, secondary actions in
  `Secondary Actions:`. The client's `_compact` (`ui_control.py:232-239`) drops `ID:`/`Help:`,
  folds `Description: NAME, Value: VAL` into `NAME: VAL`, and strips the `Description:` label
  after a role token.
- Element numbers are assigned by a deterministic pre-order walk and held in a per app
  snapshot, so a number refers to the same element between a `get_app_state` and the actions
  that follow it (contract 3.5). The snapshot is replaced on the next `get_app_state` for that
  app.
- Output is bounded well under `MAX_STATE_CHARS = 12000` (node cap, offscreen pruning, field
  length cap) so useful elements are not truncated away.

Conforming example this helper writes:

```
<app_state>
standard window Description: Chat with Acme Team
  1 static text Description: Messages in chat with Priya Nair
  2 text Description: See you at 3pm
  3 button Description: Attach, ID: btn_attach, Help: Add a file
  4 text field Description: Message, Value: Running five minutes late
  5 button Description: Send, ID: btn_send, Secondary Actions: Send Later
</app_state>
```

After `_trim_state` / `_compact` the client holds:

```
standard window Description: Chat with Acme Team
  1 static text Messages in chat with Priya Nair
  2 text See you at 3pm
  3 button Attach
  4 text field Message: Running five minutes late
  5 button Send, Secondary Actions: Send Later
```

Verified against the unchanged client: `resolve({"element":"Send"})` returns index `5`,
`risk("click", Send)` returns `high`, `risk("click", Attach)` returns `low`,
`open_conversation` returns `["Priya Nair"]`, and `check_recipient(to="Sam Lee")` raises.

## Safety critical labels (read this before changing UiaTree)

Two client side guards read element labels straight out of the `<app_state>` tree, and they
only work if the labels are accurate:

- **`risk()`** runs the `RISKY` word regex (`send|delete|pay|...`, `ui_control.py:83-86`) over
  the clicked element's label line. If a Send or Delete control comes back with an empty or
  generic name, `RISKY` finds nothing and the action runs with **no confirmation card**. The
  only backstop (`ui_control.py:302-303`) fires when a clicked index has no line at all, not
  when it has a line with a weak name.
- **`check_recipient()`** reads the open conversation's name from a `_CONVO` matching line
  (`ui_control.py:309-310`), for example `static text Description: Messages in chat with
  Priya Nair`. If the chat header is phrased differently the wrong recipient check is skipped.

So `UiaTree.BuildName` recovers a human name from, in order: `Name`, `LegacyIAccessible`
name, `LabeledBy`, `HelpText` (icon only buttons often keep the action word here, for example
a trash icon tooltip "Delete"), then descendant text. Do not weaken that chain. Any control
whose action is irreversible must carry its real action word in `Description:`.

## Conformance checklist (from the contract, section 6)

1. Discoverable as a single executable through `cfg.ui.mac_cua`, `$VA_MAC_CUA`, bundled
   `va-mac-cua(.exe)`, or `references/mac-cua`. (This helper: use `cfg.ui.mac_cua` or
   `$VA_MAC_CUA`; see discovery notes above for the bundled caveat.)
2. Runs headless and text only, tolerating `MAC_CUA_SCREENSHOTS=0` and
   `PYINSTALLER_RESET_ENVIRONMENT=1`.
3. Newline delimited JSON-RPC 2.0 on stdio, one single line per message, stdout flushed per
   message, logs to stderr only.
4. Answers `initialize` within 30 s with a non error result, then accepts
   `notifications/initialized`.
5. Tolerates the client answering any helper initiated request with `result: {}`; does not
   rely on elicitation.
6. Implements all eight `tools/call` names with the section 2.2 argument shapes, including
   `element_index` as a string.
7. Returns MCP text content; failures set `isError: true` with a readable message.
8. `get_app_state` emits the `<app_state>` grammar with roles drawn from the `_ROLE` set.
9. Element numbers are deterministic and stable for a window state between a `get_app_state`
   and the actions referencing it.
10. Every actionable control carries an accurate name in `Description:` so irreversible
    controls trip `RISKY`.
11. The open conversation's recipient appears in a `_CONVO` matching line for send capable
    apps.
12. No tool call blocks past 60 s; bounded tree walks, errors returned as `isError`.
13. `list_apps` enumerates apps and windows with round trippable `window_id` values (this
    helper uses the native window handle as `window_id`).
14. Exits within 3 s of `terminate()` (the stdin loop ends on pipe close) and is safe to
    relaunch mid session.

## Per app UIA coverage caveats

UIA quality varies a lot by app framework. Known rough edges:

- **Win32 custom and icon only controls** (older desktop apps, custom toolbars) frequently
  expose an empty `Name`. The name recovery chain helps, but a control that is genuinely
  unnamed will produce a weak label. Treat such apps with care: a Send or Delete button with
  no accessible name silently defeats the risk gate. Prefer apps with real accessibility.
- **Electron and Chromium apps** (Slack, Teams, VS Code, Discord) render a large, deep UIA
  tree. The node cap and offscreen pruning keep `get_app_state` inside the budget, but a very
  busy window can be truncated; narrow by `window_id` or scroll to reach more.
- **WinUI 3 / UWP / WPF** apps generally have good UIA names and patterns and work well.
- **Web content inside a browser** is exposed through UIA but can be slow and noisy; the 55 s
  budget protects against a wedged page, returning `isError` rather than hanging.
- **Conversation headers** differ per app. The recipient guard needs a line that matches one
  of the `_CONVO` phrasings (`messages in chat with`, `chat with`, `conversation with`,
  `to:`, ...). If a given chat app names its header differently, `check_recipient` cannot
  function for it; this is a client regex limitation, not something the helper can fix alone.
- **`press_key` modifiers** use Windows semantics; `cmd`/`command` are mapped to Ctrl. The
  client's `RISKY_KEYS` gate matches `cmd|command|super|ctrl` plus a destructive key set, so
  `alt+` based destructive chords on Windows would not be escalated by the client without a
  client side regex change.
- **Role label cosmetics**: a few role tokens (`standard window`, `text area`, `search
  field`, `combo box`, `slider`) are not in the client's `_compact` role strip list, so their
  lines keep the literal `Description:` prefix after compaction (for example `standard window
  Description: ...`). This is harmless: it is context, the safety regexes still see the words,
  and those roles are rarely targeted by visible name. It matches how the client's own regexes
  behave and is not a defect in the emitter.
