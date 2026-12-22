# Building and running Parachute on Windows

This is the end-to-end Windows build. The brain (the Python agent) is shared with macOS; the
"hands" and "ears" are native helpers written for Windows. For how the Python layer is wired and
which capabilities exist, see `python-setup.md`. For the native helper contracts, see
`uia-contract.md` and `listener-contract.md`.

## What runs on Windows

- `prototype/` (shared Python): the agent loop, the fast-path router, the deterministic safety
  gate, and `WinHands` (`tools_win.py`) plus the app index (`apps_win.py`). Selected by
  `platform_api.build_hands` when `sys.platform` is `win32`.
- `prototype/helpers/uia/` (C#): the UIA accessibility bridge `va-uia.exe`, the Windows
  counterpart of mac-cua. Reads and drives other apps, and carries real control labels into the
  risk gate.
- `prototype/helpers/listen_win/` (Rust): the microphone listener `va-listen.exe`, the Windows
  counterpart of `listen.swift`. Hotkey, VAD, 16 kHz WAV clips.
- The Tauri shell (`app/src-tauri`): the menu-bar / tray app around the local server. Windows
  overrides live in `tauri.windows.conf.json`.

## Prerequisites

- Python 3.12 or newer (and optionally `uv`, https://docs.astral.sh/uv/).
- Rust toolchain (https://rustup.rs) for the listener and the Tauri shell.
- .NET 8 SDK (https://dotnet.microsoft.com/download) for the UIA bridge.
- Node.js (https://nodejs.org) for the Tauri CLI.
- Ollama (https://ollama.com) with a model: `ollama pull qwen3:4b-instruct`.
- A speech model for voice mode: `pip install faster-whisper`, or install Handy.

## 1. Python environment

```
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

This creates `.venv`, installs the pinned requirements, and installs the optional Windows
capability packages (`keyring`, `send2trash`, `pywin32`, `pycaw`, `comtypes`, `win10toast`).
Every one has a fallback, so none is strictly required.

## 2. Configure and run from source

```
.\va.cmd setup      :: guided configuration (model endpoint, hotkey, and so on)
.\va.cmd serve      :: start the local server
```

Run from source, the listener is built on first use with `cargo` from
`prototype/helpers/listen_win`, and the UIA bridge is found through `cfg.ui.uia`, `$VA_UIA`, or
`prototype/helpers/uia`. To use a prebuilt bridge without packaging, point `$VA_UIA` at a
`va-uia.exe` you built with `app\build-uia.ps1`.

## 3. Build the native helpers

```
powershell -ExecutionPolicy Bypass -File app\build-uia.ps1          :: -> binaries\va-uia-<triple>.exe
powershell -ExecutionPolicy Bypass -File app\build-listen-win.ps1   :: -> prototype\bin\va-listen.exe
```

## 4. Package the desktop app

```
powershell -ExecutionPolicy Bypass -File app\build-server.ps1
cd app
npm install
npm run tauri build
```

`build-server.ps1` freezes the Python server to
`app\src-tauri\binaries\voice-agent-server-<triple>.exe` (bundling `va-listen.exe` inside it) and
then builds the UIA bridge. `npm run tauri build` reads `tauri.conf.json` merged with
`tauri.windows.conf.json`, so it bundles `voice-agent-server` and `va-uia` as sidecars and
produces an NSIS installer under `app\src-tauri\target\release\bundle\nsis`.

If `icons\icon.ico` is ever missing or you change the artwork, regenerate all icons with
`npm run tauri icon icons\icon.png`.

## Status and what still needs a real Windows machine

The Python layer is implemented and the full test suite passes on macOS (494 passed, 1
Windows-only test skipped). The native helpers and the Windows branches in `platform_api`,
`ui_control`, `session.py`, and the Tauri `main.rs` are written to their contracts but have not
been compiled or run on Windows here. First-run items to verify on a real machine:

- The C# bridge and Rust listener compile (`dotnet publish`, `cargo build`) and the listener's
  VAD threshold is calibrated for your microphone (see `listener-contract.md`).
- The ctypes paths in `platform_api` (Credential Manager, toasts) and the Recycle Bin trash/undo
  behave as intended; Recycle Bin undo is the weakest link and depends on `pywin32`/`winshell`.
- The faster-whisper fallback transcribes acceptably, or Handy is used instead.
- The Tauri tray app starts the frozen server, shows the pill and confirmation windows, and
  quits the server tree cleanly (`taskkill /T`).
