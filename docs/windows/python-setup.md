# Windows Python layer: setup, dependencies, calibration

This covers the Windows port of the Parachute Python layer (the agent, the hands, and the
platform seam). The native helpers (the UIA bridge `va-uia.exe` and the speech listener) are
built separately; see `docs/windows/uia-contract.md` and `docs/windows/listener-contract.md`.

## What the Python layer uses

The Windows hands live in `prototype/tools_win.py` (class `WinHands`), backed by
`prototype/apps_win.py` for the installed-app index, and are selected by
`prototype/platform_api.build_hands` when `sys.platform` is `win32`. The UIA bridge is
discovered by `prototype/ui_control.find_mac_cua`, which on Windows looks for a single
executable `va-uia.exe`.

## Optional pip dependencies

Everything below is optional. Each has either a built-in fallback or a clear
"not available on Windows yet" message, so the agent runs without any of them, just with
fewer capabilities. Install only what you need.

| Package | Enables | Fallback when missing |
| --- | --- | --- |
| `keyring` | API keys in Windows Credential Manager | ctypes CredRead/CredWrite in `platform_api` |
| `send2trash` | `trash_files` to the Recycle Bin | `winshell`, then `SHFileOperation` via ctypes |
| `pywin32` (`win32com`, `win32gui`) | undo of a Recycle Bin delete, File Explorer selection, resolving `.lnk` targets for `quit_app` | a message pointing at the Recycle Bin; Explorer selection returns empty; `quit_app` on a shortcut is declined |
| `winshell` | Recycle Bin delete and restore helpers | ctypes / pywin32 paths above |
| `pycaw` + `comtypes` | `set_volume` (system volume) | `ToolError` "not available on Windows yet" |
| `win10toast` | `notify` toasts | PowerShell BurntToast, then no-op |

Suggested install for the full experience:

```
pip install keyring send2trash pywin32 pycaw comtypes win10toast
```

The frozen desktop build should bundle whichever of these ship with the app; none is a hard
import, so a missing one never breaks startup or the test suite.

## Capabilities on Windows

Fully implemented (a real Windows equivalent of the macOS behavior):

- App control through the UIA bridge: `ui`, `ui_risk`, `ui_describe` (same safety gate and
  recipient check as macOS, just a different helper executable).
- App index and launch: `app_names`, `open_app` (Start Menu shortcuts via `os.startfile`),
  `quit_app` (taskkill; needs the shortcut target, so pywin32 helps), `frontmost_app`
  (GetForegroundWindow).
- Files: `list_folder`, `open_file`, `move_files`, `undo_last` (move), `search_files`
  (filename search under the home folder), `trash_files` (Recycle Bin).
- Web: `open_url`, `web_search` (default browser via the shell).
- Media: `media_control` (media keys), `set_volume` (with pycaw).
- Windows list: `list_windows` (EnumWindows).
- Mail: `gmail_search` and `gmail_compose` open Gmail in the browser.
- Memory: `remember`, `recall`, `forget`, and the memory-first half of `lookup_contact`
  (shared, platform-neutral code).

Gracefully degraded (clear "not available on Windows yet", honest rather than faked):

- `create_reminder`, `list_reminders`, `create_event`, `list_events`: Apple Reminders and
  Calendar (EventKit) have no cheap Windows equivalent. An Outlook/Graph path could be added
  later.
- `lookup_contact` beyond what the user has told us to remember: no system Contacts source.
- `gmail_compose` attachments: the draft opens and the files are revealed in File Explorer to
  drag in; automatic injection into the browser draft is not wired up.
- `gmail_search` results: the search opens in the browser but results are not read back.
- `finder_selection`: returns the File Explorer selection when pywin32 is present, otherwise
  an empty result.
- `set_volume` without pycaw, and `list_windows` where EnumWindows cannot run.

## Calibration and runtime notes

- Recycle Bin undo matches files by their original path read from the shell. If several
  deleted items share a name and origin, restore the ambiguous ones by hand from the Recycle
  Bin. The confirmation note deliberately matches the macOS wording ("Say 'undo' to put them
  back.").
- `quit_app` sends a graceful close (taskkill without `/F`). A hung app is left alone rather
  than force-killed.
- The home-folder safety guard blocks anything outside the user profile, the whole `AppData`
  tree, and the bare top-level profile folders (Documents, Desktop, Downloads, and so on),
  mirroring the macOS `~/Library` and whole-folder guards.
- The UIA bridge must be a single `va-uia.exe` (the source-checkout launcher shape used on
  macOS relies on a POSIX `.venv/bin/python` and is not used on Windows). Point `cfg.ui.uia`
  or `$VA_UIA` at the executable, or drop it next to the frozen server, or under
  `prototype/helpers/uia`.

## Running the tests

From the repo root:

```
python -m pytest tests -q
```

The Windows-specific unit tests are in `tests/test_windows_port.py`. The cross-platform ones
(path safety, app-name resolution, exe discovery, move/undo, file search, the degradation
paths) run everywhere. Tests that need real Windows APIs are guarded with
`@pytest.mark.skipif(sys.platform != "win32", ...)` and skip cleanly on macOS and Linux.
