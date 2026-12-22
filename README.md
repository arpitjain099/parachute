# Parachute

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Platform: macOS 14+ Apple silicon](https://img.shields.io/badge/platform-macOS%2014%2B%20Apple%20silicon-lightgrey.svg)

**[Website and demo](https://arpitjain.fyi/parachute/)**

A local-first voice and screen agent for macOS. Tap Right Option, talk, and it drives your Mac, with the network off.

![Parachute demo](docs/demo-hero.gif)

Speech, reasoning, and control all run on your own machine.

## What it does

![Parachute use cases](docs/demo-usecases.gif)

## How it works

1. Tap Right Option and speak. Parachute listens only while you hold a session, never in the background.
2. Your speech becomes text on-device with Handy. The audio never leaves your Mac.
3. A local model (Qwen3 4B through Ollama) reads the text and picks a tool: open an app, draft a reply, search files, set a reminder, change a setting, and so on.
4. Parachute carries out the action through the macOS accessibility layer, the same way a person would click and type.
5. Anything risky (send, delete, pay, pressing Return) pauses on a confirmation card until you approve it.

With the default setup every step runs on your machine, so it keeps working with the network off.

## Install

macOS 14 or later on Apple silicon, or Windows 10 or later.

Homebrew (macOS):

```sh
brew install --cask arpitjain099/parachute/parachute
xattr -dr com.apple.quarantine /Applications/Parachute.app
```

Or grab an installer from the [latest release](https://github.com/arpitjain099/parachute/releases/latest):

- macOS (Apple silicon): the `.dmg`. Not notarized yet, so right-click the app and choose Open the first time.
- Windows (x64): the `-setup.exe`. Click "More info" then "Run anyway" on the SmartScreen prompt.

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
- macOS (14+ on Apple silicon) is the supported platform. A Windows port is in progress: the
  agent, the safety gate, and the control layer are built and tested, and the native helpers and
  packaging are written but not yet verified on a real Windows machine. See
  [docs/windows/build.md](docs/windows/build.md). No Linux yet.
- Not code-signed, so the first-launch "Open Anyway" step is unavoidable for now.

## Built on

- [Handy](https://github.com/cjpais/Handy) for on-device speech-to-text.
- [Ollama](https://ollama.com) for running the local model.
- [mac-cua](https://github.com/hyprcat/mac-cua) (Apache-2.0) for macOS accessibility control.

## License

MIT. See [LICENSE](LICENSE).
