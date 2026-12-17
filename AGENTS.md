# Rules for Coding Agent

1. Read relevant parts of `SPEC.md` before coding. Before implementing a layer, read matching projects in `references/` and follow their approach. Name source files studied in PR description.
2. Never copy code from projects marked reference-only or ideas-only. For vendoring, copy into `third_party/<name>/` with `LICENSE` and `SOURCE.md` (repo URL + commit), and update `THIRD_PARTY_NOTICES.md`.
3. Do not edit upstream Handy files except at small hook points marked `// AGENT-HOOK`.
4. Prefer maintained dependency over new custom code. Pin versions. Justify each new dependency in PR.
5. Every tool must ship with JSON schema, risk level, dry-run fake, and tests. High-risk tools always require confirmation. Release builds must not allow confirmation bypass.
6. Never build AppleScript, shell commands, or JavaScript by interpolating user/model text into script source. Pass arguments as parameters.
7. No network calls except: model downloads in `models.json`, user-configured LLM URL, and user-configured MCP servers. No telemetry.
8. Store secrets only in macOS Keychain or Windows Credential Manager.
9. Keep prompts in `agent/prompts/` as plain files. Keep tool descriptions short for small-model reliability.
10. Every PR must run unit tests and dry-run eval, and report eval score delta.
11. Execute one roadmap phase at a time. Do not start next phase until current gate passes.
