# Voice Agent

Open-source, local-first voice commands for the Mac: dictation, quick commands ("open Slack", "volume 30") and short tasks ("email John about Friday's meeting"). Speech-to-text and the language model run on your Mac by default; bring your own OpenRouter key only if you want to.

**Status:** Phase 0 prototype (see [SPEC.md](SPEC.md), section 11). Works with an unmodified [Handy](https://github.com/cjpais/Handy) install.

## Try it

```sh
./scripts/setup.sh        # guided: model, Handy, background server, permissions
```

Then hold Handy's post-processing hotkey (default Option+Shift+Space) and say "open Calculator". Full guide, commands to try, and troubleshooting: [docs/POC.md](docs/POC.md).

No microphone handy? `./va say "open calculator"`, or add `--dry-run` to change nothing.

## Layout

| Path | What |
| --- | --- |
| `prototype/` | Phase 0 agent: router, tools, Gmail skill, server, CLI (`./va`) |
| `prototype/applescript/` | Constant AppleScripts; user text only ever arrives as arguments |
| `prototype/prompts/` | Prompt templates as plain files |
| `models.json` | Model catalog (local models you can pick from) |
| `tests/commands.jsonl` | The command test set that gates each phase |
| `tests/test_*.py` | Unit, safety and integration tests (`.venv/bin/python -m pytest tests`) |
| `references/` | Git-ignored clones of the projects we learn from (`scripts/fetch-references.sh`) |

## License

MIT. Third-party components and their licenses: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
