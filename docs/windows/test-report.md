# Parachute — Windows build & test report

First end-to-end build + smoke test of the Windows port on a real machine.

- **Repo commit:** `1fd2e00` ("Release workflow: ship the installers that built even if one OS leg fails")
- **Date:** 2026-12-22
- **Tester note:** run non-interactively (no human at the screen). Where a check needs
  human eyes on pixels (tray icon art, a toast popping, a webview visibly rendering), that
  is called out explicitly rather than marked PASS. Process state, child-process spawning,
  window handles, HTTP responses, Recycle Bin contents and on-disk effects *were* observed.

## Environment

| | |
|---|---|
| OS | Windows 11 Home, 10.0.26300 (64-bit) |
| RAM | ~8 GB (`/api/state` reports `ram_gb: 7`) |
| Already installed | git 2.52.0, Node v24.14.1 / npm 11.11.0, uv 0.11.2, Python 3.14.3 |
| Installed for this build | .NET SDK 8.0.428, Rust 1.100.1 (stable-x86_64-pc-windows-msvc), VS 2022 Build Tools 17.14 (MSVC 14.44 + Windows SDK 10.0.26100 — required for the MSVC linker Rust/Tauri need), PyInstaller 6.22.3, optional Windows capability pkgs (keyring, send2trash, pywin32, pycaw, comtypes, win10toast) |
| Could NOT install | **Ollama** — `winget install Ollama.Ollama` failed (exit 12), disk was full at the time |
| Build host triple | `x86_64-pc-windows-msvc` |

## Build

All four build stages **succeeded** and produced an installer, but three required
intervention. The `nsis` installer `Parachute_0.1.0_x64-setup.exe` (79.6 MiB) was produced,
installed silently to `%LOCALAPPDATA%\Parachute`, launched, and ran. See "Build issues" below
for the fixes that were needed.

| Stage | Result |
|---|---|
| `scripts\setup.ps1` | venv created (CPython 3.12.13 via uv), requirements installed. Optional capability pkgs **failed** (see B1). |
| `app\build-server.ps1` | **Failed first run** (see B2), succeeded after installing PyInstaller. Built `va-listen.exe` (Rust), froze `voice-agent-server-<triple>.exe`, published `va-uia-<triple>.exe` (C#). |
| `npm ci` | OK (2 pkgs). |
| `npm run tauri build` | **Failed first run** — disk full (see B3). Succeeded after freeing ~2.8 GB. Compiled the Rust shell and produced the NSIS installer. |
| Installer | Ran via `/S` (unsigned; built locally so no Mark-of-the-Web / SmartScreen). Installed `voice-agent.exe`, `voice-agent-server.exe`, `va-uia.exe`, uninstaller. |

## Test results (Step 2)

| # | Item | Result | Detail |
|---|---|---|---|
| a | App launches, tray icon, no crash | **PASS*** | `voice-agent.exe` launched and stayed alive the whole session; spawned `voice-agent-server.exe`; top-level window handle present (title `dev.opensourceskydive.voiceagent-siw`); WebView2 profile created, 0 Crashpad reports. *Tray-icon artwork not visually confirmed (headless). |
| b | Tray → Settings opens, window renders | **UNVERIFIED** | Can't click the tray menu headlessly. Constituents verified: WebView2 initialized with no crash; the settings page itself renders over HTTP (item c). Literal "tray → Settings opens" not exercised. |
| c | `/health` JSON + `/app/settings.html` page | **PASS** | `/health` → HTTP 200 `application/json`: `{"ok": true, "dry_run": false, ... "model": "qwen3:4b-instruct", "cloud": null}`. `/app/settings.html` → HTTP 200 `text/html`, 31,128 bytes (`<title>Parachute settings</title>`). |
| d | Cloud section + "Add a cloud key" + provider dropdown + hint switching | **PASS*** | `/api/brain/providers` returns the 6 providers in order: OpenRouter, OpenAI, Google Gemini, Anthropic (Claude), DeepSeek, Custom — each with a distinct `key_hint` (`sk-or-v1-...`, `sk-...`, `AIza...`, `sk-ant-...`, `sk-...`, empty). Client JS (`web/app/settings.html`) has the `Add a cloud key` button, builds `<select id="or-provider">` from those, and re-derives the hint on change. *Backend + client code verified; rendered webview not photographed headlessly. |
| e | Paste key → Validate → Use → cloud badge → back to local | **SKIP** | No API key available in this environment (checked env for ANTHROPIC/OPENAI/OPENROUTER/GEMINI/DEEPSEEK — none set). |
| f | Local Ollama model shows "in use" | **SKIP** | Ollama is not installed (its winget install failed on disk space); nothing listening on :11434. (`/api/state` reports `ollama: true`, but that is the configured/catalog default, not a running instance — no model can actually be "in use".) |
| g | App control — trigger a command | **PASS** | `POST /v1/chat/completions {content:"open notepad"}` → Notepad launched (new `Notepad` process observed). Routed by the deterministic fast-path (`fast_intents.match_open` → `open_app`), no LLM needed. Log: `[16:14:04] fast_intent 'open notepad' -> Opened notepad (993 ms)`. |
| h | Risky-action gate: trash a throwaway file → asks first → undo restores | **MIXED — gate PASS, action FAIL** | **Gate asks first (PASS):** trashing `~\Downloads\throwaway.txt` paused on a confirmation (`kind=confirm`, tool `trash_files`, title "Move 1 file to Trash?", `default=cancel`), and the file was untouched until I answered. **Action fails (FAIL):** after confirming, the trash errored — `~\Downloads\throwaway.txt doesn't exist` — file never reached the Recycle Bin, and `/api/undo` → 409 "nothing to undo". Root cause is a real Windows bug (I1). |
| i | Toast notifications for confirmations/results | **FAIL / UNVERIFIED** | Results do surface **in-app** (seen in `/api/activity`). OS **toasts are a fallback** only used when no app window is polling (`AgentService.notify` returns early when `app_present()`). That fallback is broken here: `win10toast` raises `ModuleNotFoundError: No module named 'pkg_resources'` on import; `platform_api.notify` swallows it (and the WinRT / BurntToast fallbacks aren't installed), so nothing is shown. No toast was visually confirmed. |

## How commands are triggered on Windows

Three paths, all converging on `AgentService.submit()`:
1. **Hotkey (voice):** tap **Right Alt** (the Windows stand-in for macOS Right Option) to open a
   listening session — handled by the Rust `va-listen.exe` (hotkey + VAD + 16 kHz clips).
   `/health` reports the session hotkey as `option_right`.
2. **On-screen bar:** type a command into the app's input.
3. **Local HTTP API:** `POST http://127.0.0.1:8765/v1/chat/completions` (loopback-only; this is
   what the automated tests used). Voice was not exercised (no mic / Handy not installed).

## Top issues

### I1 — Trash/move of a file-by-name is broken on Windows (path expansion) — **highest impact**
`expand_path()` (`prototype/tools.py:54`) only recognizes a **forward-slash** home prefix:
```python
if s.startswith("~/"):
    return home / s[2:]
```
But the Windows file index stores paths with **backslashes** (`str(p).replace(home_str, "~")`
→ `~\Downloads\throwaway.txt`). Proven directly against the frozen venv:
```
expand_path('~/Downloads/throwaway.txt') -> C:\Users\Yuki\Downloads\throwaway.txt   # ok
expand_path('~\\Downloads\\throwaway.txt') -> C:\Users\Yuki\~\Downloads\throwaway.txt  # BROKEN
```
Net effect: any trash/move of a file located by search fails with "… doesn't exist", so the
confirmation gate is exercised but the action never completes, and undo has nothing to restore.
Fix: normalize separators / also match `~\` (e.g. `s.startswith(("~/", "~\\"))`, and split on
both separators) in `expand_path`.

### I2 — Toast notifications don't work (`win10toast` import fails)
`win10toast` does `from pkg_resources import Requirement` at import time; `pkg_resources`
(setuptools) isn't present, so it raises `ModuleNotFoundError`. `platform_api.notify` swallows
all backends silently, and WinRT / BurntToast fallbacks aren't installed → no notification.
Fix: ship `setuptools`/`pkg_resources`, or drop `win10toast` for `winrt`/`windows-toasts`, or
pin a win10toast fork that doesn't import pkg_resources.

### I3 — `scripts\setup.ps1` never installs the optional capability packages
Line 29 uses `& $venvPy -m pip install …`, but a **uv-created venv has no pip**, so it dies with
`No module named pip` — the `keyring / send2trash / pywin32 / pycaw / comtypes / win10toast`
packages (Credential Manager for cloud keys, Recycle Bin, toasts, volume) are silently skipped.
The requirements step just above correctly uses `uv pip install`; the optional step should too.
Worked around by installing them with `uv pip install`.

### I4 — `app\build-server.ps1` aborts under Windows PowerShell 5.1 before it can self-install PyInstaller
The PyInstaller probe `& $py -c "import PyInstaller" 2>$null` writes a traceback to stderr; with
`$ErrorActionPreference = "Stop"`, PS 5.1 promotes that native-command stderr to a terminating
error and the script dies **before** the `if ($LASTEXITCODE -ne 0) { install }` block that is
meant to handle exactly this. Worked around by pre-installing `pyinstaller==6.22.3`. Fix: guard
the probe (e.g. `try { & $py -c "import PyInstaller" } catch {}` and test `$LASTEXITCODE`, or
`$ErrorActionPreference='Continue'` around it).

### I5 — Large disk footprint; Tauri release build needs several GB free
The full toolchain + a Tauri release compile exhausted the disk mid-build
(`os error 112 / no space on device`); the build only completed after freeing ~2.8 GB of caches.
Worth a documented free-space prerequisite (the C++ Build Tools alone are multi-GB).

### I6 — Minor: benign `ConnectionAbortedError (WinError 10053)` in the server log
A client aborted a `/api/*` poll mid-response (`server.py:754 do_GET → _send`). One request
thread, non-fatal, app kept running — but it prints a full traceback; worth catching
`ConnectionAbortedError` in `_send` to keep the log clean.

### Build warnings (non-blocking)
- `va-listen` (Rust): `value assigned to stream is never read` (`src/audio.rs:94`).
- `voice-agent` (Rust): `function any_main_window_visible is never used` (`src/main.rs:241`).

## Logs collected (Step 3)

No crashes. `voice-agent.exe` + `voice-agent-server.exe` stayed up throughout; WebView2 Crashpad
had 0 reports. `%LOCALAPPDATA%\Parachute\logs\app-server.log`:
```
Note: Handy isn't connected yet (Handy not installed). Run ./va handy connect. ...
Parachute listening on http://127.0.0.1:8765/v1  (model: qwen3:4b-instruct at http://127.0.0.1:11434/v1)
----------------------------------------
Exception occurred during processing of request from ('127.0.0.1', 50451)
Traceback (most recent call last):
  ...
  File "prototype\server.py", line 754, in do_GET
  File "prototype\server.py", line 676, in _send
ConnectionAbortedError: [WinError 10053] An established connection was aborted ...
----------------------------------------
[16:14:04] fast_intent  'open notepad' -> Opened notepad.  (993 ms)
[16:16:55] skill:files  'delete the throwaway.txt file' -> ~\Downloads\throwaway.txt doesn't exist  (4716 ms)
```

## Summary

The Windows port **builds, installs, launches, serves its UI, and executes app-control commands**
on a real Windows 11 machine — a solid first run. The headline functional bug is **I1** (home-path
expansion is POSIX-only, so file trash/move — and thus the risky-action + undo flow — fails), with
**I2** (toasts) next. The build itself works but needs three script fixes (**I3–I4**) and a
free-space note (**I5**). Voice (Handy), cloud keys (no key), and local Ollama were not exercised in
this run.
