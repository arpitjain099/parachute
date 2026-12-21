# Parachute

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Platform: macOS 14+ Apple silicon](https://img.shields.io/badge/platform-macOS%2014%2B%20Apple%20silicon-lightgrey.svg)

A voice and screen agent for macOS that runs on your own machine, so the whole loop (hearing you, reasoning, and acting) can happen with the network off.

Tap the Right Option key once, then talk. The agent transcribes what you said on-device, decides what to do with a local model, and drives your Mac through the accessibility API: opening apps, clicking and typing in them, drafting a Gmail message, finding a file, setting a reminder, answering a question, or searching the web. Every pause in your speech is treated as one command. If you would rather not talk, there is a text box on the on-screen bar where you can type the same command.


![Parachute demo](docs/demo-hero.gif)

## 20 seconds, in words

You tap Right Option. The bar shows it is listening. You say "open Notes and start a new note." It opens Notes and creates a note. You pause, then say "write a title, groceries for the weekend." It types that in. You say "set a reminder for 6pm to leave for the station." It prepares the reminder and, because that one sticks around after you, shows a small confirmation card before it commits. You tap to confirm. The whole time, the Wi-Fi could be off.

## Why this one

The point of this project is privacy and offline operation, not model variety.

- Speech-to-text runs on-device through [Handy](https://github.com/cjpais/Handy). There is no cloud transcription step.
- The language model runs on-device through [Ollama](https://ollama.com), defaulting to Qwen3 4B Instruct.
- It works with no internet connection and no API key. Nothing is required to phone home, and there is no telemetry.
- Actions that are hard to take back (send, delete, pay, or pressing Return) ask for confirmation first with a card. There is a stop control if you want to halt it.

## Quickstart

macOS 14 or later on Apple silicon.

Guided install:

```sh
git clone https://github.com/arpitjain099/parachute.git
cd parachute
./scripts/setup.sh
```

The script walks through pulling the local model and granting the accessibility and microphone permissions macOS requires. You can also build the Tauri app from source if you prefer.

The app is not code-signed yet, so the first launch needs a right-click and "Open Anyway" in Finder, or an "Open Anyway" from System Settings > Privacy & Security.

Then: tap Right Option once and talk. Each pause is one command. To fix a mis-hear, or to work without speaking, type the command into the text box on the bar instead.

## Runs with the network off

This is the part worth checking yourself. Turn off Wi-Fi, then use it. Transcription, reasoning, and control all keep working, because all three run locally. A cloud agent that streams your screen to a model cannot make that promise, since the model lives on someone else's server.

## Models

- Default: Qwen3 4B Instruct, served locally by Ollama. No key, no account.
- Optional: a cloud model through your own OpenRouter key, if you want a larger model for a particular task. This is opt-in and never required. With no key set, the app stays fully local.

## Safety and privacy

- Password fields are never read.
- Risky actions (send, delete, pay, pressing Return) show a confirmation card before they run.
- A stop control lets you interrupt at any point.
- No telemetry. With the default local setup, nothing leaves the machine.

## Honest limitations

This is an early prototype. It does the things above today, and it will have rough edges.

- Typing into individual Excel cells is a known gap.
- macOS 14+ on Apple silicon only. No Windows or Linux yet.
- Not code-signed, so the first-launch "Open Anyway" step is unavoidable for now.
- Accuracy depends on the local model and on how clearly macOS exposes a given app through its accessibility tree. Some apps cooperate better than others.

## How it's built

This stands on mature open source rather than reinventing it:

- [Handy](https://github.com/cjpais/Handy) for on-device speech-to-text.
- [Ollama](https://ollama.com) for running the local model.
- [mac-cua](https://github.com/hyprcat/mac-cua) (Apache-2.0) for macOS accessibility control.

The app shell is Tauri.

## License

MIT. See [LICENSE](LICENSE).
