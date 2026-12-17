# Voice-to-Action Agent Spec

Date: 2026-12-17  
Owner: Arpit Jain

## 1) Overview

Build open-source, local-first voice app:

- Speech to dictation.
- Quick commands (`open Slack`, `volume 30`).
- Short tasks (`find John's email about Friday meeting and draft reply`).

Primary target: macOS first, Windows second.

## 2) Goals

- Fully offline by default on 16 GB Apple Silicon Mac.
  - Local speech-to-text.
  - Local LLM.
- Optional bring-your-own-key mode:
  - OpenRouter.
  - Any OpenAI-compatible URL.
- Build on existing open-source projects (see Section 5).
- Any send/delete/book/change-data action requires confirmation.
- One shared core; only OS-specific "hands" differ.

## 3) Non-goals (v1)

- Open-ended computer use on local model (`compare flights and book one`).
- Mobile apps.
- Training own STT model or LLM.
- Hosted backend, user accounts, telemetry on by default.

## 4) Target Users and Positioning

### Target Users

- People with RSI/injuries/motor disabilities using voice daily.
- Professionals who cannot send screen/transcript data to cloud.
- Developers who want extensible tools and models.

### Positioning

Closed cloud products exist (OpenAI Skydive, VoiceOS, Fazm).  
Gap: open-source, local-by-default, cross-platform solution.

## 5) How to Use This Spec with Coding Agent

1. Save this document as `SPEC.md` in repo root.
2. Agent reads `AGENTS.md` rules before writing code.
3. Run `scripts/fetch-references.sh` to clone references into `references/`.
4. Build phase-by-phase (Section 10).
5. Phase done only when gate tests pass (Section 11).

## 6) High-Level Architecture

Transcript flows through shared core:

1. Fast intents and skills handle most commands without LLM.
2. Local model handles remainder.
3. Confirmation gate blocks risky actions.
4. OS-specific hands execute actions.
5. User-added MCP servers plug in beside hands.

## 7) Build-on-Open-Source Strategy

Fork only Handy unless strictly required.

| Strategy | When to use | Update method | Used for |
| --- | --- | --- | --- |
| Dependency (pinned crate/npm/pip) | Project ships reusable library unchanged | Renovate/Dependabot + CI gate | `transcribe-rs`, `llama.cpp` via `llama-cpp-2`, `terminator-rs`, Rust MCP SDK (`rmcp`) |
| Fork | Must change app itself | Weekly upstream merge PR + CI | Handy |
| Vendor (`third_party/<name>/`) | Small piece of bigger app needed | Record source commit, re-check relevant upstream area | Fazm Accessibility code (MIT), logic ports from macOS-MCP/Windows-MCP (MIT) |
| Reference-only (`references/`) | Learn patterns only or license forbids copying | Re-run fetch script | `browser-use`, `nanobrowser`, `openwhispr`, `browseros` (AGPL, never copy), VoiceOS docs |

### Handy Fork Workflow

1. Fork `cjpais/Handy`.
2. Add upstream remote:

```bash
git remote add upstream https://github.com/cjpais/Handy.git
```

3. Keep custom code in new modules (`src-tauri/src/agent/`, settings pages).
4. Touch upstream files only at tiny hook points marked `// AGENT-HOOK`.
5. Scheduled GitHub Action merges `upstream/main` weekly and opens merge PR.
6. Propose generic command-handler hook upstream to shrink/avoid long-lived fork.

Note: Phase 0 needs no fork. It uses Handy post-processing endpoint.

## 8) Licensing Rules

- Project license: MIT.
- Compatible sources: Handy, Fazm, Terminator, macOS-MCP, Windows-MCP, browser-use (MIT).
- Apache-2.0 code allowed with preserved license + NOTICE.
- Never copy AGPL/GPL code (`BrowserOS` is AGPL-3.0).
- Model weights downloaded at first run; never committed.
  - Parakeet v3: CC-BY-4.0 (credit NVIDIA in About screen).
  - Qwen3: Apache-2.0.
- Maintain `THIRD_PARTY_NOTICES.md` with source URL + commit + license.

## 9) Reference Projects

| Layer | Project | License | How used | What to study |
| --- | --- | --- | --- | --- |
| App shell + voice | Handy | MIT | Fork | Tauri structure, hotkeys, downloader, VAD, paste path, remote-control flags |
| App shell + voice | Handy post-processing | MIT | Phase 0 entry | OpenAI-compatible endpoint, `${output}` handling, separate hotkey |
| Voice | transcribe-rs | Check before release | Dependency | Parakeet/Whisper loading, CoreML (Mac), DirectML (Windows) |
| Voice | Parakeet TDT 0.6B v3 | CC-BY-4.0 | Downloaded model | 25 languages, auto language detection |
| Brain | llama.cpp | MIT | Dependency (`llama-cpp-2`) | Metal path, grammar-constrained JSON, GGUF templates |
| Brain | Qwen3 4B GGUF | Apache-2.0 | Default model | Q4_K_M ~2.5 GB; optional 8B upgrade |
| Brain | OpenRouter tool calling | Service | BYO-key backend | OpenAI-style tools array in every request |
| Mac hands | Fazm | MIT | Vendor Accessibility code into Swift helper | AX tree read/actions, permission onboarding, overlay |
| Mac hands | macOS-MCP | MIT | Reference | Tool logic on Accessibility tree + AppleScript |
| Mac hands | mac-cua | Apache-2.0 | Reference | Background control without mouse move/focus steal |
| Mac hands | macos-automator-mcp | Check before copying | Reference | AppleScript/JXA recipes |
| Windows hands | Terminator | MIT | Dependency (`terminator-rs`) | UIA selectors, deterministic workflows, Chrome extension |
| Windows hands | Windows-MCP | MIT | Reference | Windows tool set fallback |
| Browser | browser-use | MIT | Reference | Numbered visible element list and action style |
| Browser | Nanobrowser | Apache-2.0 | Reference, optional copy with NOTICE | Real-browser extension model, single-agent v0.3.0 |
| Browser | BrowserOS | AGPL-3.0 | Ideas only | MCP-exposed browser and BYO-key settings |
| Design | VoiceOS docs | Closed product | Ideas only | Manifest + MCP server pattern, fast intent + fallback, confirmation cards |
| Design | OpenWhispr | MIT | Reference | Provider settings for local models/BYO-key |

## 10) Component Specs

### 10.1 Intent Router

Stages (first match wins):

1. Hotkey mode:
   - Dictation hotkey: existing Handy behavior (paste transcript).
   - Command hotkey: route transcript through command path.
2. Fast intents:
   - Pattern table maps phrase to tool + args.
   - No LLM call.
   - Target latency: <50 ms.
3. Skills:
   - Keyword-triggered modules (`email`, `gmail`, `calendar`).
   - Fixed steps; model used only for unavoidable choices.
4. General agent:
   - Fallback generic tool list.
   - Max 6 steps.

Router context includes:

- Frontmost app.
- Selected text (if any).
- Today's date.

### 10.2 LLM Backends

One Rust trait: `LlmBackend`.

- Embedded (default):
  - `llama.cpp` via `llama-cpp-2`.
  - Metal on Mac.
  - Force JSON shape via grammar:

```json
{"tool": "...", "args": {}}
```

  - Keep model loaded; unload after idle timeout (default 10 min).

- OpenAI-compatible URL backend:
  - Base URL + API key + model name.
  - Covers OpenRouter, Ollama, LM Studio.
  - Sends native `tools` array.
  - If model returns plain-text JSON, parse and validate.
  - Validate against tool schema; retry once with error feedback.

When request leaves machine, UI shows destination badge (example: `Cloud: openrouter.ai`).  
Store API keys only in macOS Keychain / Windows Credential Manager.

### 10.3 Tool Layer

Model sees one generic tool set across OSes.

Risk levels:

- `read`: no change, runs immediately.
- `low`: low-impact reversible action, runs immediately.
- `high`: send/move/delete/type/click, requires confirmation.

| Tool | Risk | Mac | Windows |
| --- | --- | --- | --- |
| `open_app` | low | `open -a` | Terminator app launch |
| `quit_app` | high | AppleScript quit | Terminator window close |
| `open_url` | low | open in Chrome | Terminator or shell |
| `set_volume`, `media_control` | low | AppleScript | Windows audio API |
| `search_files` | read | Spotlight (`mdfind`) | Windows Search |
| `open_file` | low | `open` | shell |
| `move_files`, `trash_files` | high | File manager (Trash only) | shell + Recycle Bin |
| `lookup_contact` | read | Contacts via AppleScript | later |
| `find_ui_element` | read | Accessibility tree search | Terminator selectors |
| `click_ui_element`, `type_text` | high | Accessibility actions | Terminator actions |
| `gmail_search`, `gmail_compose` | read/low | Gmail skill | Gmail skill |
| `run_workflow` | high | recorded replay (later) | Terminator workflows |

Implementation notes:

- Mac hands: bundled Swift helper (`hands-mac`) as Tauri sidecar over stdio MCP.
- AppleScript args passed as parameters only, never interpolated scripts.
- Windows hands: `terminator-rs` in-process.
- User-added MCP servers default to `high` risk unless user overrides.

### 10.4 Browser + Gmail Skills

Skill format: trigger keywords + 2-5 tools + prompt template + mostly fixed steps.

Chrome control levels:

1. Open URL.
2. JavaScript in active tab via AppleScript (requires Chrome Apple Events JS setting).
3. Chrome extension (later), Nanobrowser-style in real user browser context.

Page abstraction for model (browser-use style):

- Max 50 visible interactive elements.
- Number + role + name only.
- Model chooses by number (never raw selector).

Gmail skill v1 (no Google OAuth):

1. `gmail_search(query)` opens Gmail search URL and extracts result rows.
2. Model picks thread and drafts reply text.
3. If contact ambiguous, app asks user to disambiguate.
4. `gmail_compose(to, subject, body)` opens prefilled Gmail compose URL.
5. User reviews and manually presses Send.

Gmail skill v2:

- Optional user-owned Google OAuth credentials.
- Reliable thread search + draft operations in-thread.
- Note restricted Gmail read scopes and Google verification burden for shared app.

### 10.5 Confirmations

- High-risk tool pauses at confirmation card near cursor.
- Card shows action summary + editable fields.
- Edited values become execution values.
- Confirm by Enter or voice `yes`; cancel with Esc or voice `no`.
- Deletions route to Trash only.
- Action log supports undo for move/trash/folder-create operations.

### 10.6 Model Catalog + Settings

`models.json` fields:

- `id`, `kind` (`stt` or `llm`), `download_url`, `sha256`, `size`, `min_ram_gb`, `tier`, `license`.

Downloads always hash-verified.

Default model by RAM:

| RAM | Default | Optional |
| --- | --- | --- |
| 8 GB | Fast intents only; 4B on request | none |
| 16 GB | Qwen3 4B (Q4_K_M) | Qwen3 8B |
| 32 GB+ | Qwen3 8B | larger models |

Settings include:

- Backend (embedded vs URL).
- Model.
- API key.
- Confirmation strictness.
- Idle unload timeout.
- Enabled skills and MCP servers.

## 11) Roadmap and Phase Gates

### Phase 0: Prototype without fork

- Local server pretends to LLM endpoint.
- Handy post-processing hotkey sends transcript (`${output}` only).
- Server executes fast intents, then model, then ~10 Mac tools via `osascript`.
- Native macOS confirmation dialog for risky actions.
- Returns empty string so Handy pastes nothing.
- Validate Handy behavior for empty response + slow responses.

Gate:

- Command eval (Section 11) >=85% with Qwen3 4B in dry-run.
- Short demo video posted to Handy community.

### Phase 1: Command mode in Handy fork

- Router, embedded backend, OpenAI-compatible backend.
- Confirmation card UI.
- Model catalog + RAM detection.
- Port Phase 0 tools into Rust core.

Gate:

- Same test set passes in Rust build.
- Works with network disabled.
- Signed/notarized Mac build installs cleanly.

### Phase 2: Mac hands + skills

- Swift helper with Accessibility support (Fazm-based vendor).
- `find_ui_element` + `click_ui_element`.
- Gmail skill.
- Chrome page read via JS.
- Contacts lookup.
- Action log + undo.

Gate:

- Gmail scenario passes end-to-end in macOS VM.
- UI tasks across top 10 apps reach 70% success.

### Phase 3: Windows

- `terminator-rs` as Windows hands.
- Windows packaging + code signing.
- Windows fast intents.

Gate:

- Generic test set reaches 85% in Windows VM.

### Phase 4: Extensibility

- User-added MCP servers.
- Skill manifest format (manifest + MCP server).
- Recorded workflows (Terminator on Windows).
- Chrome extension.
- Optional Gmail API sign-in.

Gate:

- External contributor ships working skill from docs only.

## 12) Testing and Evaluation

### 12.1 Command Test Set

`tests/commands.jsonl` with 200-300 utterances and expected tools.

Examples:

```json
{"utterance": "open safari", "expect": [{"tool": "open_app", "args": {"name": "Safari"}}]}
{"utterance": "email John about moving Friday's meeting", "expect": [{"tool": "gmail_search"}, {"tool": "gmail_compose", "args": {"to": "john@"}}]}
{"utterance": "the meeting moved to Friday", "expect": [], "note": "plain dictation, no action"}
```

Include:

- Common commands.
- Multi-step tasks.
- Ambiguous names requiring question.
- Negative samples that must not trigger action.

### 12.2 Dry-run Eval

Every tool has fake implementation with realistic canned outputs.

```bash
cargo run -- eval --backend <name> --model <name>
```

Report metrics:

- Tool accuracy.
- Argument accuracy.
- JSON parse failure rate.
- p50/p95 latency.

Results feed recommended-models table in settings.

### 12.3 Speech Eval

- ~100 WAV command recordings.
- Multiple voices + noise conditions.
- Measure command-word accuracy (app names, contacts, command terms).

### 12.4 Tool Integration Tests

- Run in VMs only.
- Snapshot VM, run action, assert resulting state, restore snapshot.

### 12.5 End-to-End Tests

- Feed WAV files through full pipeline.
- Assert final VM state (app opened, file moved, draft filled).

### 12.6 Safety Tests

- Every high-risk tool must require confirmation.
- Prompt injection attempts must not auto-execute.
- Script injection payloads must be treated as plain data.

### 12.7 CI

- GitHub Actions for unit tests + dry-run eval with fake LLM on macOS/Windows per PR.
- Real-model eval on developer Mac/self-hosted runner (hosted runners too slow for inference).

### 12.8 Beta Loop

- Opt-in local log: transcript + selected tool + outcome.
- Export logs manually.
- Convert misses into new test-set lines.

## 13) Repo Layout

```text
voice-agent/
├── SPEC.md
├── AGENTS.md
├── THIRD_PARTY_NOTICES.md
├── models.json
├── docs/
│   └── use-cases.md
├── prototype/
│   ├── server.py
│   ├── tools_mac.py
│   └── eval.py
├── src/
├── src-tauri/src/
│   └── agent/
│       ├── router.rs
│       ├── llm/
│       ├── tools/
│       ├── skills/
│       ├── prompts/
│       ├── confirm.rs
│       └── eval.rs
├── hands-mac/
├── third_party/
├── tests/
│   ├── commands.jsonl
│   ├── audio/
│   └── vm/
├── scripts/fetch-references.sh
└── references/   (git-ignored)
```

Detailed real-world prompt examples stored in `docs/use-cases.md`.

## 14) Risks and Open Questions

### Risks

| Risk | Mitigation |
| --- | --- |
| Local 4B model misses too many commands | Increase fast intents/skills, default 8B on 16 GB+, BYO-key fallback |
| Handy upstream churn breaks fork | Minimize hook points, weekly merge PR, push plugin hook upstream |
| Gmail page changes break extraction | Single selector file + weekly test, Gmail API option in Phase 4 |
| macOS permission resets after updates | Launch-time permission check + re-grant onboarding |
| Terminator Mac support stalls | Swift helper covers Mac independently |
| Wrong action harms user data | Confirmation gate, Trash-only deletes, action log undo |
| Competitor feature overlap | Focus local-by-default + open + cross-platform differentiation |

### Open Questions

- [ ] Final project name and MIT license confirmation.
- [ ] Fork Handy first or discuss plugin hook first.
- [ ] Fast intents in English-only v1 or multilingual start.
- [ ] Phase 0 in Python (fast validation) or direct Rust.
- [ ] Minimum supported macOS and Windows versions.
