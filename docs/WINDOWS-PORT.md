# Windows Port Plan: Parachute (screen-dictate-software)

Read-only audit of `/Users/arpitjain/Downloads/screen-dictate-software`. No files were changed.

Parachute is a local voice-control agent for macOS: a Tauri menu-bar shell (Rust) wraps a
Python HTTP server; the server runs an agent loop against a local OpenAI-compatible LLM
(Ollama); speech-to-text is done by Handy; the agent acts on the machine through AppleScript,
a Swift EventKit/CGWindow helper, Spotlight, and the mac-cua accessibility bridge.

The good news up front: the architecture already separates "brain" from "hands". The agent
loop, LLM layer, prompts, intent router, HTTP server, config, session state machine, and the
entire web UI are platform-neutral Python/HTML. The macOS coupling is concentrated in about
six files plus two Swift helpers and two shell build scripts. A Windows port is a rewrite of
the "hands" and the "ears/keys", not of the agent.

---

## 1. macOS-specific dependency inventory

### 1a. The control layer (acting on other apps)

| What | File:line | macOS API / mechanism |
| --- | --- | --- |
| mac-cua accessibility bridge: the whole "use any app" capability (click/type/read any window by element number) | `prototype/ui_control.py:1-356`; wired in `prototype/tools_mac.py:252-256` | mac-cua (Apache-2.0, pinned commit) speaks MCP over stdio; internally uses macOS `AXUIElement` Accessibility APIs. Launched as a frozen child process (`find_mac_cua` `ui_control.py:93-120`), `MAC_CUA_SCREENSHOTS=0` patch `ui_control.py:123-128` |
| AppleScript runner (all scripted-app actions) | `prototype/osa.py:1-78` | `/usr/bin/osascript` invoked with a `.applescript` program file + argv (`osa.py:25-44`); error-code mapping incl. `-1743` automation-blocked, `-128` cancelled (`osa.py:47-61`) |
| 16 AppleScript programs | `prototype/applescript/*.applescript` | Finder, Contacts, Reminders, Music, Spotify, Chrome JS injection, Apple Mail compose, native confirm/choose/edit dialogs, system volume, notifications |
| Frontmost-app lookup | `prototype/tools_mac.py:292-293` | `lsappinfo front` / `lsappinfo info` |
| Launch app / open file / open URL / reveal-in-Finder | `prototype/tools_mac.py:321, 348, 484, 664` | `open` / `open -a <App>` / `open -R` |
| Quit app | `prototype/tools_mac.py:356` -> `applescript/quit_app.applescript` | AppleScript `tell application ... to quit` |
| Running-process check (Spotify) | `prototype/tools_mac.py:386` | `pgrep -x` |
| File search | `prototype/tools_mac.py:399-400` | Spotlight `mdfind -onlyin` (name + content index) |
| Media control, volume, contacts, reminders, Chrome-read, Gmail attach | `tools_mac.py:379-388, 568, 602, 695, 706, 743` | AppleScript via `osa.run(...)`; Gmail attach injects JS into Chrome via AppleScript (`tools_mac.py:586-707`) |
| Home-folder path assumptions (`~/Library`, home-only file ops) | `tools_mac.py:334-349` (`_safe_file`), `apps.py:11-17` (`/Applications`, `/System/Applications`) | POSIX paths + macoS app bundle layout |

### 1b. Calendar / windows helper (Swift)

| What | File:line | macOS API |
| --- | --- | --- |
| `va-calendar` Swift helper: calendar read/add, permission probing, window enumeration | `prototype/helpers/calendar.swift:1-173` | EventKit (`EKEventStore`), Contacts (`CNContactStore`), AppleEvents permission probe (`AEDeterminePermissionToAutomateTarget` `calendar.swift:104-111`), Accessibility trust (`AXIsProcessTrusted` / `AXIsProcessTrustedWithOptions` `:102-103, 149-151`), window list via `CGWindowListCopyWindowInfo` (`:152-170`) |
| Compiled with `swiftc` on demand or at build | `tools_mac.py:51`, `app/build-server.sh:23` | `swiftc -O` |
| Callers | `tools_mac.py:434, 714, 737`; `doctor.py:128-182` | all permission checks and calendar/window tools route here |

### 1c. The ears + hotkey (Swift listener)

| What | File:line | macOS API |
| --- | --- | --- |
| `va-listen` Swift helper: mic capture, VAD segmentation, speech scoring, global hotkey | `prototype/helpers/listen.swift:1-352` | `AVAudioEngine` input tap + `AVAudioConverter` (`:180-301`); Apple on-device `SoundAnalysis` `SNClassifySoundRequest` speech classifier (`:50-72, 204-207`); global hotkey via `NSEvent.addGlobalMonitorForEvents` watching keyCode 61 = Right Option (`:304-323`); `NSApplication` run loop (`:332-352`) |
| Compiled with `swiftc` on demand or at build | `session.py:46-59`, `app/build-server.sh:25` | `swiftc -O` |
| Spawned by session mode | `session.py:105-108` (`subprocess.Popen([va-listen, CLIP_DIR])`) | stdin words `listen/mute/quit`, stdout JSON lines |

### 1d. Speech-to-text (Handy integration)

| What | File:line | macOS coupling |
| --- | --- | --- |
| Handy data dir, settings file, hooks | `handy.py:23-30` | `~/Library/Application Support/com.pais.handy`; `/Applications/Handy.app` (`:27`) |
| Transcription hook script injected into Handy | `handy.py:32-48` | POSIX `#!/bin/sh` script (`$(cat; printf x)`, `dirname`, exec) |
| Headless transcription of a clip | `session.py:62-73` | `/Applications/Handy.app/Contents/MacOS/handy --transcribe-file <wav> --json` (`session.py:26, 66`) |
| Handy version read / running check / quit / launch | `handy.py:55-65, 227-238` | `defaults read ...Info.plist`, `pgrep -f Handy.app/...`, `osascript ... to quit`, `open -a Handy` |

### 1e. Permissions model

| What | File:line | macOS mechanism |
| --- | --- | --- |
| TCC permission descriptions | `app/src-tauri/Info.plist:7-18` | `NSMicrophoneUsageDescription`, `NSAppleEventsUsageDescription`, `NSContacts/Reminders/CalendarsFullAccessUsageDescription` |
| Permission state probing (never-prompting) | `calendar.swift:72-151`; `doctor.py:140-182` | EventKit/Contacts auth status, AppleEvents consent status, `AXIsProcessTrusted` |
| "Open the right Settings pane" deep links | `server.py:111` | `x-apple.systempreferences:` URL scheme |
| API keys in Keychain | `config.py:110-118` | `security find-generic-password` |
| Full-name lookup | `config.py:97` | `id -F` |
| RAM detection (model recommendation) | `doctor.py:22` | `sysctl -n hw.memsize` |

### 1f. The Tauri shell (Rust)

| What | File:line | macOS coupling |
| --- | --- | --- |
| Activation policy, title-bar overlay, Reopen/Dock handling | `app/src-tauri/src/main.rs:159-172, 274-277, 388-390, 480-481` | `ActivationPolicy::Regular`, `TitleBarStyle::Overlay`, `RunEvent::Reopen`, all `#[cfg(target_os = "macos")]` |
| `macos-private-api` feature; macOS bundle target | `Cargo.toml:12`; `tauri.conf.json:19-43` | dmg/app targets, `minimumSystemVersion: 13.0` |
| Server shutdown via `kill -TERM` | `main.rs:313` | POSIX `kill`; the `#![windows_subsystem]` attr (`main.rs:6`) already anticipates Windows |
| Bundled external binaries | `tauri.conf.json:33-36`; `app/build-server.sh`, `app/build-mac-cua.sh` | PyInstaller one-file + swiftc; triple is `aarch64-apple-darwin` |

---

## 2. Already cross-platform and reusable as-is

These need little or no change. They are the majority of the logic and all of the agent
intelligence.

- **Agent loop / intent router** `prototype/agent.py` (700 lines). Pure Python: fast-intent
  routing, skills, capped tool loop, injection handling. Imports only `fast_intents`,
  `llm`, `apps`, `skills`, `tool_specs`, `tools`. No OS calls. `MAX_SCREEN_CHARS`
  (`agent.py:27`) is a mac-cua tuning constant but is just an int.
- **LLM layer** `prototype/llm.py` (298 lines). OpenAI-compatible over `urllib`. Works
  against Ollama/LM Studio/llama.cpp/OpenRouter identically on Windows.
- **Prompts** `prototype/prompts/{system,gmail_draft,gmail_extract}.txt`. Text. The system
  prompt mentions macOS behaviours and will need light wording edits, not a rewrite.
- **Fast intents** `prototype/fast_intents.py` (793 lines). Text normalization and routing to
  tool *names*; only dependency is `AppIndex` (`:15`). The tools it routes to are the Mac
  ones, so the router stays but its targets change.
- **Tool spec registry** `prototype/tool_specs.py`. No platform references at all; the
  JSON-schema tool catalogue is reusable verbatim. mac-cua tools are registered at runtime
  (`tools_mac.py:256`), so a UIA layer can register an equivalent set the same way.
- **HTTP server** `prototype/server.py` (723 lines). `http.server` + threading, loopback-only,
  Origin/Host anti-rebinding checks. A handful of mac touchpoints to swap: `osa.notify`
  (`:221`), the Settings deep-link map (`:111`), `open <url>` (`:353`), and the lazy imports
  of `handy`/`doctor`. The job queue, routing, `/api/*`, SSE all port unchanged.
- **Session state machine** `prototype/session.py`. The state logic (off/listening/paused,
  filler/yes/no/stop/pause regexes, turn context, idle timeout, ordered transcription) is
  platform-neutral. Only two seams are Mac-bound: `listen_helper()` (`:46-59`) and
  `handy_transcribe()` (`:62-73`), both already injectable via the `spawn`/`transcribe`
  constructor args (`session.py:84-86`). This is a clean port boundary by design.
- **Config / memory / text / catalog / eval / fakes / live / agent_types / runtime**: all
  Python logic. `config.py` has two Mac calls (`id -F` `:97`, Keychain `:110-118`) behind
  small functions. `runtime.py:23` imports `tools_mac.MacHands`; this is the single line
  that selects the hands implementation and is the natural place for a platform switch.
- **Entire web UI** `prototype/web/` (`settings.html`, `app/{popover,pill,orb,confirm,
  onboarding,settings}.html`, `app.css`, `app.js`). Served over HTTP into a webview; fully
  portable. Only onboarding copy that explains macOS permissions needs rewriting.
- **Tauri shell skeleton** `app/src-tauri/src/main.rs`. Tauri v2 is cross-platform and
  supports tray icons on Windows. The window orchestration, `/api/ui` polling, server spawn,
  and tray menu port directly; the `#[cfg(target_os = "macos")]` blocks are already fenced.

---

## 3. Windows equivalent for each macOS-only piece

### Control layer -> Windows UI Automation (UIA)

mac-cua has no Windows build; macOS Accessibility (`AXUIElement`) does not exist on Windows.
The equivalent is **UI Automation (UIAutomationClient / `IUIAutomation`)**, which exposes the
same tree-of-elements model (control type, name, value, patterns like Invoke/Toggle/Value/
Scroll) that `ui_control.py` already assumes.

The crucial insight: `ui_control.py` only talks to mac-cua over MCP stdio with a fixed set of
tools (`list_apps`, `get_app_state`, `click`, `type_text`, `press_key`, `set_value`, `scroll`,
`perform_secondary_action` `ui_control.py:37-77`). So the port is "write a process that speaks
the same stdio protocol, backed by UIA" and almost all of `ui_control.py` (the client, the
risk/recipient/resolve/trim logic, the numbered-element UX) is reused unchanged.

- Recommended implementation: a small **C# helper** using `System.Windows.Automation` (or the
  newer `Interop.UIAutomationClient`), or Python with `uiautomation`/`pywinauto` + `comtypes`.
  C# gives the most faithful, fastest UIA access and ships as a self-contained exe, matching
  the frozen-binary model (`find_mac_cua` `ui_control.py:93-120` just needs a Windows path).
- It must emit the same `<app_state>` numbered-tree text that `_trim_state`/`_compact`
  (`ui_control.py:223-239`) parse, so the regexes keep working. Define that contract once.
- Scripted single-app actions (quit, volume, media, contacts, reminders, Chrome JS, Mail) that
  are AppleScript today become either UIA actions or **PowerShell**:
  - Launch/open/quit: `Start-Process`, `start`, `Stop-Process`; `os.startfile` for open-file.
  - Volume/media: media keys via `SendInput`, or a tiny helper using the Core Audio
    `IAudioEndpointVolume` COM interface.
  - Contacts: Windows has no system address book equivalent; back this with the local memory
    store (`memory_contact` is already consulted first, `tools_mac.py:558`) and/or the
    People/Graph API only if the user is on Microsoft 365. Honest answer: this tool degrades.
  - Reminders/Calendar: Windows has no EventKit. Options are the Microsoft Graph API (requires
    online auth, out of the "runs locally" spirit) or ICS file creation. Flag as a gap.
  - Chrome JS injection (Gmail read/attach `tools_mac.py:586-707`): there is no AppleScript-
    equivalent "tell Chrome to eval JS". On Windows this needs the Chrome DevTools Protocol
    (CDP) over a debug port, which is materially more fragile. Recommend deferring Gmail
    attach/read; keep `gmail_compose` because it is just a `mailto`/URL open.
- File search: Spotlight -> **Windows Search** via the `SystemIndex` OLE DB provider (ADO /
  `Search.CollatorDSO`) through PowerShell, or `Everything`'s SDK if present, or a bounded
  `os.walk` fallback. `search_files` (`tools_mac.py:397-430`) is self-contained behind one
  method, so this swaps cleanly.
- Frontmost app (`tools_mac.py:292-293`): `GetForegroundWindow` + `GetWindowThreadProcessId`
  via `ctypes`/pywin32.
- Window enumeration (currently `calendar.swift windows` / `CGWindowListCopyWindowInfo`):
  `EnumWindows` + `GetWindowText` via pywin32, or UIA root children.
- App index (`apps.py:11-52`): replace `/Applications` scan with Start Menu `.lnk`
  enumeration (`%ProgramData%\Microsoft\Windows\Start Menu`, `%APPDATA%\...\Start Menu`) plus
  `App Paths` registry and installed-apps registry. The alias table and fuzzy matching
  (`difflib`) stay.
- `_safe_file` home-folder guard (`tools_mac.py:334-349`): swap `~/Library` for the Windows
  profile layout (`%USERPROFILE%`, exclude `AppData`), keep the "no whole top-level folder"
  rule.

### Hotkey -> Windows global hotkey

Right Option tap (keyCode 61, `listen.swift:304-323`). Windows has no "Right Option"; the
natural analogue is **Right Alt (AltGr)** or a chosen modifier tap. Implement with either:
- `RegisterHotKey` (Win32) for a chord like Ctrl+Alt+Space (simplest, reliable, no admin), or
- a low-level keyboard hook `SetWindowsHookEx(WH_KEYBOARD_LL)` if you want the "tap a lone
  modifier, but not when held as a modifier" behaviour that `listen.swift:312-321` implements.

The tap-vs-hold distinction and the `{"key":"toggle"}` stdout event live in the listener, so
this is folded into the listener rewrite below.

### STT -> Handy on Windows, or a replacement

Handy is itself a cross-platform Tauri app, so Handy on Windows likely exists. But the
*integration* here is Mac-specific in three ways that each need verifying or replacing:
1. **Data/paths** (`handy.py:23-30`): `~/Library/Application Support/com.pais.handy` ->
   `%APPDATA%\com.pais.handy` (or wherever the Windows build stores `settings_store.json`).
   Mechanical.
2. **The transcription hook** (`handy.py:32-48`) is a `#!/bin/sh` script. Windows has no
   executable shebang; this needs a `.bat`/`.cmd` or a hooks mechanism Handy's Windows build
   actually supports. **Unverified** that Handy on Windows runs hooks at all.
3. **Headless `--transcribe-file`** (`session.py:66`): must confirm the Windows Handy binary
   exposes the same CLI flag and JSON output. **Unverified.**

Honest recommendation: do not assume Handy on Windows is drop-in. The cleaner path for a
Windows port is to **drop the Handy dependency for session-mode transcription** and run a
local STT engine directly inside the listener: **whisper.cpp** (`whisper-cli`) or
**faster-whisper** (CTranslate2) transcribing the same 16 kHz mono WAV clips the listener
already writes (`listen.swift:143-158`). `session.py` already injects `transcribe`
(`:85`), so this is a one-function swap. Keep Handy only if you confirm its Windows CLI.
Note Parakeet (Handy's default model) is NVIDIA-oriented; whisper.cpp runs on any CPU.

### AppleScript tools -> PowerShell / UIA

Covered above per tool. Summary: UI actions -> UIA helper; process/launch/volume -> PowerShell
or small COM/Win32 helpers; native confirm/choose/edit dialogs (`applescript/confirm,choose,
edit_field` driven by `ui.py:41-76`) -> the dialogs are already also rendered as HTML cards in
the Tauri app via `live.py` (WebAsker/WebConfirmer, `runtime.py:30-34`), so on Windows you can
rely on the web confirmation card and skip the native-dialog AppleScript entirely. `ui.py`
becomes a thin no-op or is bypassed.

### Permissions -> Windows model

Windows has no per-app TCC gate for automation, microphone is the main consent surface
(Settings > Privacy > Microphone, and apps can detect denial). So:
- Drop `Info.plist` usage strings; add a Windows app manifest and the microphone capability
  handling (the listener already emits "no microphone, or microphone access is off"
  `listen.swift:198`).
- `doctor.py` permission probes (`:140-182`) and `calendar.swift` status modes collapse to a
  much smaller set on Windows: mic access, and "is the UIA helper present". Replace the
  `x-apple.systempreferences:` deep links (`server.py:111`) with `ms-settings:` URIs
  (`ms-settings:privacy-microphone`).
- Keychain (`config.py:110-118`) -> **Windows Credential Manager** (`cmdkey` / DPAPI /
  `keyring` library). Small, isolated.
- `id -F` (`config.py:97`) -> `%USERNAME%` / `GetUserNameEx`. `sysctl hw.memsize`
  (`doctor.py:22`) -> `GlobalMemoryStatusEx` via `ctypes` or `wmic`/CIM.

### Swift listener -> Rust or C# equivalent

`listen.swift` is the densest native component: AVFoundation capture, a hand-tuned energy-VAD
with hysteresis and preroll (`listen.swift:76-178`), Apple's `SoundAnalysis` speech
classifier, a global hotkey, and a stdio line protocol. The port must reproduce its exact
stdout contract (`{"ready"}`, `{"key":"toggle"}`, `{"speaking"}`, `{"clip","secs","speech"}`,
`{"mic"}`, `{"error"}` `listen.swift:5-12`) because `session.py` parses those lines.

Options, best first:
- **Rust** (fits the existing Tauri/Rust toolchain): `cpal` for mic capture, port the VAD math
  verbatim (it is plain float arithmetic), `RegisterHotKey`/low-level hook for the toggle, and
  write WAV directly. The one piece with no direct analogue is Apple's `SoundAnalysis` speech-
  vs-noise confidence (`listen.swift:50-72`). Replace with **WebRTC VAD** or **Silero VAD**
  (both run locally; Silero is a tiny ONNX model) to produce the `"speech"` score that
  `session.py:28` (`MIN_SPEECH = 0.5`) thresholds on.
- **C#** (NAudio + Windows.Media or Silero-via-ONNXRuntime) if you also write the UIA helper in
  C# and want one language for both native helpers.

Because the clip format and JSON contract are fixed, the Rust/C# listener drops in behind
`session.py:_spawn` with no changes to the session state machine.

### Tauri shell

Tauri v2 builds for Windows (MSI/NSIS). Changes: add Windows bundle targets in
`tauri.conf.json:19-22`; the `#[cfg(target_os = "macos")]` activation-policy and title-bar
blocks already compile out; `kill -TERM` (`main.rs:313`) needs a Windows branch (the child's
stdin-close path already exists, or use `taskkill`); tray icon works; `open <url>`
(`main.rs:423`) -> `cmd /c start`. `externalBin` triple becomes `x86_64-pc-windows-msvc`.

---

## 4. Effort estimates and phased plan

Estimates assume one engineer familiar with Python and comfortable with either Rust or C#.
They are build-and-test effort, not calendar time.

| Component | Effort |
| --- | --- |
| Platform switch in `runtime.py`/`config.py` (hands selection, keychain, name, RAM) | 1-2 days |
| `apps.py` Windows app index (Start Menu + registry) | 2-3 days |
| PowerShell/Win32 single-app tools (launch, open, quit, volume, media, file search, frontmost, windows) | 1 week |
| Windows listener (mic + VAD + hotkey + WAV + stdio), Rust or C#, incl. Silero/WebRTC VAD | 1.5-2.5 weeks |
| Local STT swap (whisper.cpp/faster-whisper) behind `session.transcribe` | 3-5 days |
| UIA control helper speaking the mac-cua stdio contract (the big one) | 2-4 weeks |
| Permissions/onboarding/doctor rework + web copy | 1 week |
| Tauri Windows shell (targets, cfg branches, kill, tray) | 3-5 days |
| Calendar/Reminders/Contacts/Gmail-read: decide and stub gaps | 2-4 days to stub; weeks if fully implemented via Graph/CDP |
| Integration, packaging (MSI/NSIS), end-to-end testing | 1-1.5 weeks |

### Recommended phases

**Phase 0 - split the seam (no behaviour change).** Introduce a `Hands` protocol and move the
platform switch to `runtime.py:23`. Put `id -F`, Keychain, `sysctl`, `open`, notifications
behind tiny platform shims. Verify macOS still passes its tests. This de-risks everything
after it and is worth doing even before any Windows work. ~3-4 days.

**Phase 1 - smallest viable Windows slice (push-to-talk + open app + type text).** Target: a
Windows user taps the hotkey, speaks "open Notepad", "type hello world", and it happens.
Requires: Tauri Windows shell (minimal), Windows listener (hotkey + mic + VAD + clip), local
whisper STT, `apps.py` index, `open_app`, and a *first cut* of the UIA helper supporting only
`type_text` into the focused element + `press_key`. Skip calendar, contacts, Gmail, file ops.
This proves the whole pipeline end to end. ~4-5 weeks.

**Phase 2 - full UIA control.** Flesh out the UIA helper to the complete tool set
(`list_apps`, `get_app_state`, `click`, `set_value`, `scroll`, `perform_secondary_action`,
recipient checks). This is where "control any app by element number" becomes real on Windows.
~2-3 weeks on top of Phase 1's stub.

**Phase 3 - scripted tools and file ops.** Volume/media, file search (Windows Search), move/
trash (Recycle Bin via `SHFileOperation`), frontmost/windows, `gmail_compose` (mailto).
~1-1.5 weeks.

**Phase 4 - the long-tail / decide-or-drop.** Calendar, Reminders, Contacts, Gmail read/attach.
Each lacks a clean local Windows analogue. Recommend shipping Phases 1-3 first and treating
these as explicit "not on Windows yet" or Graph-API-gated features.

---

## 5. Single hardest / riskiest component

**The UIA control helper that replaces mac-cua (`ui_control.py` backend; the capability wired
at `tools_mac.py:252-256`).**

Why it is the riskiest, not the listener:

- It is the entire value proposition ("use any app"), so it cannot be stubbed away like
  calendar can. Phases 1-3 are only interesting because of it.
- UIA and macOS Accessibility are similar in spirit but differ in every detail: control-type
  taxonomy, how focus and "value" work, which patterns an app actually implements, and above
  all **coverage**. Huge swaths of Windows software (anything Win32-custom, Electron with
  accessibility off, old MFC apps, games) expose a poor or empty UIA tree, exactly the apps
  users will try. mac-cua benefits from macOS's generally richer AX coverage. Expect to fight
  per-app quirks indefinitely.
- The safety model depends on reading labels accurately: `risk()` escalates to "ask first"
  when an element's label matches the RISKY words (`ui_control.py:83-86, 288-304`), and
  `check_recipient()` refuses a send into the wrong conversation by reading the open-chat label
  from the tree (`ui_control.py:331-339`). If UIA returns thinner or differently-worded labels,
  those guards silently weaken: a "Send" button that UIA names only "button" would bypass the
  risky-word gate. Porting the mechanism is not enough; its *accuracy* must be re-validated per
  app or the confirm-before-irreversible promise degrades.
- Performance and reliability: UIA tree walks can be slow and can hang on unresponsive apps;
  the helper must stay responsive to the 60 s MCP timeout (`ui_control.py:205`).

The listener is hard but bounded (fixed contract, well-understood audio code, VAD has known
replacements). The UIA helper is open-ended: the protocol port is a few weeks, but reaching
mac-cua-level real-world coverage and preserving the safety guarantees is the part that can
quietly consume the whole project. Budget accordingly and validate against a concrete list of
target apps early.
