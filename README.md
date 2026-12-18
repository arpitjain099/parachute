# Voice Agent

Open-source, local-first voice commands for the Mac: dictation, quick commands ("open Slack", "volume 30") and short tasks ("email John about Friday's meeting", "email my resume to Sarah", "what's on my calendar tomorrow"). Speech-to-text and the language model run on your Mac by default; bring your own OpenRouter key only if you want to.

**Status:** Phase 0 prototype (see [SPEC.md](SPEC.md), section 11). Works with an unmodified [Handy](https://github.com/cjpais/Handy) install.

## Try it

```sh
./scripts/setup.sh        # guided: model, Handy, background server, permissions
```

Then tap the right Option key and say "open Calculator". It keeps listening: every pause is one request, until you tap again or say "stop listening". Full guide, commands to try, and troubleshooting: [docs/POC.md](docs/POC.md).

No microphone handy? `./va say "open calculator"`, or add `--dry-run` to change nothing.

## Mac app

A menu bar app (onboarding, confirm cards, activity, settings) wraps the same server. Build it with
`app/build-server.sh && (cd app && npm install && npx tauri build)`; the result is
`app/src-tauri/target/release/bundle/dmg/Voice Agent_<version>_aarch64.dmg`. Tagged releases (`v*`)
build the same DMG in GitHub Actions and attach it to a draft release.

The app is not signed yet. The first time you open it, macOS says it cannot check it for malicious
software: open System Settings > Privacy & Security, scroll down, and click Open Anyway (the same
step Handy needed). How the app and server fit together: [docs/APP.md](docs/APP.md).

## Layout

| Path | What |
| --- | --- |
| `prototype/` | Phase 0 agent: router, tools, Gmail, file and calendar skills, memory, server, CLI (`./va`) |
| `prototype/web/app/` | Pages for the Mac app's windows, served by the local server |
| `app/` | Mac app shell (Tauri 2) and the script that freezes the server into it |
| `prototype/applescript/` | Constant AppleScripts; user text only ever arrives as arguments |
| `prototype/prompts/` | Prompt templates as plain files |
| `models.json` | Model catalog (local models you can pick from) |
| `tests/commands.jsonl` | The command test set that gates each phase |
| `tests/user_sim*.jsonl` | Held-out sets written as real people talk: polite, rambling, self-corrected, dictation traps, injection attempts |
| `tests/test_*.py` | Unit, safety and integration tests (`.venv/bin/python -m pytest tests`) |
| `references/` | Git-ignored clones of the projects we learn from (`scripts/fetch-references.sh`) |

## License

MIT. Third-party components and their licenses: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
