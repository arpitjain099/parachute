# Parachute

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Platform: macOS 14+ and Windows 10+](https://img.shields.io/badge/platform-macOS%2014%2B%20%7C%20Windows%2010%2B-lightgrey.svg)
[![Download the latest release](https://img.shields.io/github/v/release/arpitjain099/parachute?label=download&sort=semver)](https://github.com/arpitjain099/parachute/releases/latest)

**[Website and demo](https://arpitjain.fyi/parachute/)**

A local-first voice and screen agent. Tap Right Option (Right Alt on Windows), talk, and it drives your computer, with the network off.

![Parachute demo](docs/demo-hero.gif)

Speech, reasoning, and control all run on your own machine.

## Download

Grab the build for your machine from the **[latest release](https://github.com/arpitjain099/parachute/releases/latest)**:

| Platform | File | First launch |
| --- | --- | --- |
| macOS (Apple silicon) | `Parachute_<version>_aarch64.dmg` | Not notarized yet: right-click the app and choose Open. |
| Windows (x64) | `Parachute_<version>_x64-setup.exe` | Click "More info" then "Run anyway" on SmartScreen. |

On macOS, Homebrew installs it and handles updates:

```sh
brew install --cask arpitjain099/parachute/parachute
xattr -dr com.apple.quarantine /Applications/Parachute.app
```

## What it does

![Parachute use cases](docs/demo-usecases.gif)

## How it works

One spoken command travels this path:

```mermaid
flowchart TD
    A["Tap Right Option and speak"] --> B["Handy turns speech into text, on-device"]
    B --> C["Local model (Qwen3 via Ollama) picks a tool"]
    C --> D{"Risky? send, delete,<br/>pay, press Return"}
    D -- "no" --> E["Act through the accessibility layer"]
    D -- "yes" --> F["Confirmation card waits for your OK"]
    F -- "approve" --> E
    E --> G["Re-read the screen and report the result"]
```

1. Tap Right Option and speak. Parachute listens only while you hold a session, never in the background.
2. Your speech becomes text on-device with Handy. The audio never leaves your machine.
3. A local model (Qwen3 4B through Ollama) reads the text and picks a tool: open an app, draft a reply, search files, set a reminder, change a setting, and so on.
4. Parachute carries out the action through the operating system's accessibility layer, the same way a person would click and type. It reads the screen through that layer, not through screenshots.
5. Anything risky (send, delete, pay, pressing Return) pauses on a confirmation card until you approve it.

Every piece runs on your machine, and the optional cloud model is the only thing that can send text off it:

```mermaid
flowchart LR
    subgraph device["Your machine - nothing leaves by default"]
        mic["Microphone"] --> stt["Handy speech-to-text"]
        stt --> srv["Parachute server"]
        srv --> llm["Qwen3 via Ollama"]
        llm --> srv
        srv --> a11y["Accessibility layer"]
        a11y --> apps["Your apps"]
    end
    cloud["Optional cloud model"] -. "opt-in, your own key" .-> srv
```

With the default setup every step runs on your machine, so it keeps working with the network off.

## Quickstart (from source)

macOS 14 or later on Apple silicon.

```sh
git clone https://github.com/arpitjain099/parachute.git
cd parachute
./scripts/setup.sh
```

- Not code-signed yet, so the first launch needs a right-click then "Open Anyway" in Finder.
- Then tap Right Option once and talk. Each pause is one command. You can also type into the on-screen bar.

On Windows, run `scripts\setup.ps1` then `app\build-server.ps1` (needs the Rust toolchain, the .NET 8 SDK, and the MSVC C++ build tools). A release build of the Tauri shell needs several GB of free disk space.

## Privacy and safety

- Speech-to-text and the language model both run on-device.
- Works with the network off. No API key required.
- No logs leave your Mac. With the default setup, nothing leaves the machine.
- Password fields are never read.
- Risky actions (send, delete, pay, pressing Return) show a confirmation card first.

## Models

- Default: Qwen3 4B, served locally by Ollama. No key, no account.
- Optional: a larger model through your own OpenRouter key, opt-in only.
- With no key set, the app stays fully local.

## Honest limitations

- Typing into individual Excel cells is a known gap.
- macOS (14+ on Apple silicon) is the most polished platform. Windows (10+) is in early release: it
  builds, installs, runs, and carries out commands on a real Windows 11 machine, with the native
  helpers and packaging verified end to end. See the
  [Windows test report](docs/windows/test-report.md) for what is confirmed and what is still rough.
  No Linux yet.
- Not code-signed, so the first-launch "Open Anyway" step is unavoidable for now.

## Built on

- [Handy](https://github.com/cjpais/Handy) for on-device speech-to-text.
- [Ollama](https://ollama.com) for running the local model.
- [mac-cua](https://github.com/hyprcat/mac-cua) (Apache-2.0) for macOS accessibility control.

## License

MIT. See [LICENSE](LICENSE).
