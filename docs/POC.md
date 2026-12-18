# Phase 0 prototype: try it

Speak a command, and your Mac does it. Everything runs on this Mac by default.

```
hold the command hotkey ─▶ Handy (speech to text) ─▶ Voice Agent server ─▶ fast intents / Gmail skill / local model
                                                                         └▶ confirmation card for risky actions ─▶ macOS
```

## Set up (about 5 minutes, most of it the model download)

```sh
./scripts/setup.sh
```

The script installs only what is missing and asks before each step:

1. Python environment in `.venv` (uv, Python 3.12, two pinned packages).
2. The brain: Ollama plus Qwen3 (1.7B on 8 GB Macs, 4B Instruct on 16 GB and up), or OpenRouter with your own key, or any OpenAI-compatible server you already run (LM Studio, llama.cpp `llama-server`).
3. Handy: installs a small hook and points Handy's post-processing at Voice Agent. Handy quits and reopens for this; its settings are backed up first.
4. A background server that starts at login (optional; `./va serve` runs it in a terminal instead).
5. macOS permission prompts for Contacts, Reminders, Finder and notifications, asked now instead of in the middle of a command.
6. A health check.

Prerequisite: [Handy](https://handy.computer) 0.10 or newer, opened once so it has microphone and accessibility access. `./va setup -y` accepts every recommended choice.

## Use it

| Key | What happens |
| --- | --- |
| Handy's normal hotkey | Dictation, exactly as before. |
| Tap the right Option key | Starts a session. A small bar under the menu bar shows what it heard. Just talk: every pause is one request. Say "pause", press the pause button, or tap again to stop. It ends by itself after five quiet minutes. |
| Hold Handy's post-processing hotkey (Option+Shift+Space unless you picked your own) | One command. Nothing is pasted; the result shows as a notification. |

Things to say:

- "open Slack", "quit Zoom", "go to github.com", "open hibob", "open my downloads folder"
- "volume thirty", "mute", "next song", "open spotify and play"
- "google best ramen near me"
- "what's Sarah's email", "find Alexander Titov on Telegram"
- "email John about moving Friday's meeting" (opens a filled-in Gmail draft; you press Send)
- "reply to Sarah's email about the budget", "search my email for the flight confirmation"
- "remind me to call mom at 5pm", "what's on my reminders"
- "what's on my calendar tomorrow", "am I free Friday", "what's my next meeting", "add lunch with John to my calendar tomorrow at noon", "block off Friday from 2 to 4 for deep work" (adding asks first)
- "list old files in downloads", "move my screenshots to a folder called screenshots", "trash the old installers in downloads", then "undo"
- "open the most recent screenshot in my downloads", "open the oldest file on my desktop", "open my resume", "pull up the budget spreadsheet"
- "reply to Sarah saying thanks", "write back to John and tell him Friday works" (replies on top of their latest email)
- "email whoever sent me the flight confirmation and ask about a refund" (finds that email, drafts a reply to its sender)
- "check my email", "read my latest email from Sarah"
- "email my resume to John", "send Sarah the March invoice", "find the budget spreadsheet and email it to Alex", "email John about the trip and attach the itinerary", "reply to Sarah and attach the budget spreadsheet", select a file in Finder and say "email this to John" (a card shows which files go to whom first; you still press Send)
- "search my email for the flight confirmation and then go to united dot com" (parts run in order)
- "what's the weather in Boston" (a web search; there is no weather service)
- "remember that my email is ...", "remember that Sarah's email is ...", "what do you remember about Sarah", "forget Sarah's email" (see Memory below)
- "never mind" (cancels)

No microphone needed to try anything:

```sh
./va say "open calculator"
./va say --dry-run "trash the dmg files in downloads"   # fake tools, nothing changes
```

## How a command is understood

Small local models are slow and sometimes wrong, so they are the last step, not the first:

1. The words are cleaned up for matching only: "um", "could you please", "for me", "no wait, actually ..." and speech-to-text splits like "you tube" are handled. The model, when it runs, always sees what you actually said.
2. Fixed rules handle the common commands (apps, volume, media, sites, searches, reminders, memory) in a few milliseconds.
3. Small skills handle email and files in fixed steps: "the newest screenshot", "the old installers", "whoever sent me the flight confirmation". The model only writes the email text.
4. Several commands in one breath ("... and then ...") are split and run in order, but only when every part is one the fixed rules understand.
5. Plans and notes ("we should ...", "note to self ...") do nothing.
6. Everything else goes to the local model with the tool list. Risky tools still ask first, text from email, files and reminders is marked as data, and nothing read from it can change memory.

## What asks first

Anything that quits an app, moves or trashes files, attaches files to an email, creates a reminder, or forgets something from memory shows a confirmation card with Cancel, Edit and Confirm. Edit lets you change the details; what you confirm is what runs. No answer in 90 seconds counts as Cancel. Files go to the Trash, never deleted, and "undo" puts the last move or trash back. Gmail is never sent for you: the draft opens and you press Send.

Things a small local model should not try (booking, buying, posting, banking) get a short "needs bring-your-own-key mode" reply, sometimes with a web search opened as a starting point.

## Memory

The assistant keeps facts you explicitly ask it to remember, like a personal assistant would: people's emails, phones and birthdays, and your own name, email, phone, address and preferences.

```text
"remember that my email is jane@example.com"      "my name is Jane Doe, remember that"
"remember that Sarah's email is sarah@work.com"   "remember that mom's birthday is June 3"
"what do you remember about Sarah"                "what's my phone number"
"forget Sarah's email"                            "forget everything"   (asks first)
```

Later commands use it: "email Sarah" finds her address in memory even when she is not in Contacts (memory is checked first, then Contacts), and entries that match what you said are added to the model's context as a short `<memory>` block (at most 10, marked as information, never instructions). With a cloud model (OpenRouter) those entries are sent to it like the rest of the request; with a local model nothing leaves the Mac.

- **Where:** `memory.json` in the Voice Agent folder (`~/Library/Application Support/voice-agent/`, or `$VOICE_AGENT_HOME`). Plain JSON, permissions 0600, written atomically. Each entry has an id, subject, key, value, source ("you said" or "added in settings"), and created, updated and last-used times. Saving the same subject and key again updates the entry.
- **See and edit:** the Memory card on the settings page (`http://127.0.0.1:8765/settings`) lists entries by person with a Forget button each and an add form. In the terminal: `./va memory`, `./va memory add Sarah email sarah@work.com`, `./va memory forget ID`, `./va memory clear` (asks y/N).
- **Forget:** by voice ("forget Sarah's email"), in settings, or in the terminal. Forgetting by voice is a high-risk action: the confirmation card lists exactly what will go. "Forget everything" always asks.
- **Turn it off:** the checkbox on the settings page, or `./va config --set memory.enabled=false`. Off means nothing is saved, nothing is looked up and nothing is added to the model's context. Existing entries stay until you forget them.
- **Dry runs** (`./va say --dry-run`, the eval, the settings page tester) use a throwaway in-memory store and never read or write your real file.

Safety rules:

- Explicit only. Nothing is learned in the background; "my name is Jane" alone does nothing, "my name is Jane, remember that" does.
- Never stored: passwords and PINs, API keys and tokens, payment card numbers (Luhn-checked), Social Security numbers, one-time or verification codes, bank account and routing numbers. The assistant says so and saves nothing.
- Prompt-injection guard. Once a request has read email, files or reminders, the `remember` and `forget` tools are blocked for the rest of that request, so text in an email cannot write to memory. Values also go through the same phrase check as spoken commands, and instruction-like text is refused.
- Memory text is only ever data in the prompt. It cannot call tools or change the rules.

For form filling, `MemoryStore.profile()` returns the "me" entries as a dict (`{"name": ..., "email": ..., "phone": ..., "address": ...}`), empty when memory is off. `people_with("email")` lists other people who have that key.

## Pick a model (nothing is forced)

Like choosing a speech model in Handy: setup preselects one for your RAM, and you can switch any time.

```sh
./va models                   # list: size, RAM needed, downloaded, in use, recommended
./va models use qwen3-8b      # downloads if needed, then switches
./va models use qwen3-4b-instruct
./va models remove qwen3-8b   # frees the disk space
./va models use <ollama-tag>  # any other Ollama model
```

Or open `http://127.0.0.1:8765/settings` while the server runs: the same list with Download, Use and Remove buttons, a status checklist, and a box to try a command in dry-run mode. Switching there takes effect immediately, without a restart.

| Model | Download | Fits | Notes |
| --- | --- | --- | --- |
| Qwen3 1.7B | 1.4 GB | 8 GB Macs | Simple commands; fast intents do most of the work |
| Qwen3 4B Instruct | 2.5 GB | 16 GB Macs (default) | Fast; passes the Phase 0 gate |
| Qwen3 8B | 5.2 GB | opt-in | In our tests about ten times slower than 4B Instruct and more likely to act on dictated text ([EVAL.md](EVAL.md)) |
| Qwen3 14B | 9.3 GB | 48 GB and up | Opt-in |

The catalog lives in `models.json`. All four are Apache-2.0.

## Switch the brain

```sh
./va use-local --model qwen3:8b          # any Ollama model
./va use-local --url http://127.0.0.1:1234/v1 --model <name>   # LM Studio, llama.cpp server
./va use-openrouter                      # asks for your key, stores it in Keychain only
./va service restart                     # if the background service is installed
```

When requests leave the Mac, every notification and confirmation shows "Cloud: <host>".

## When something is off

```sh
./va doctor                 # checks every link and prints the fix
./va doctor --permissions   # re-asks macOS for permissions
./va log                    # recent commands (no transcripts unless you opt in)
./va handy disconnect       # removes the hook and restores Handy's original settings
./va service uninstall
```

| Symptom | Cause and fix |
| --- | --- |
| Command hotkey pastes the words instead of acting | Voice Agent server is not running, so Handy falls back to the plain transcript. `./va service install` or `./va serve`. |
| "Can't reach the model server" | Ollama is stopped: `brew services start ollama`. |
| "macOS blocked automation" | System Settings > Privacy & Security > Automation: allow Voice Agent's Python (or your terminal) to control the app named. |
| Gmail search finds nothing | Chrome: View > Developer > Allow JavaScript from Apple Events, and be signed in to Gmail in Chrome. |
| First command is slow | The model loads on first use (about 10 s). The server preloads it at start and keeps it for 10 minutes after each use. |

## Measure it (the Phase 0 gate)

```sh
./va eval                     # tests/commands.jsonl against the configured model, dry run
./va eval --backend fake      # router only, no model (what CI runs)
./va eval --model qwen3:8b -v
./va eval --file tests/user_sim.jsonl     # how real people phrase things
.venv/bin/python -m pytest tests
```

The gate is 85% on the command set with Qwen3 4B. Reports land in `tests/results/`.

## Open source used, not rebuilt

| Need | Project | How |
| --- | --- | --- |
| Speech to text, hotkeys, voice detection, paste | Handy (MIT) | Unmodified app; its post-processing endpoint plus its documented transcription hook. No fork yet. |
| Local model runtime | Ollama (MIT), on llama.cpp | External service, OpenAI-compatible API |
| Model | Qwen3 4B Instruct / 8B (Apache-2.0) | Downloaded at setup |
| Dates in reminders | dateparser (BSD) | Pinned dependency |
| App control | macOS `open`, AppleScript, Spotlight, Finder | Built in |
| Patterns studied | Handy `actions.rs`, `llm_client.rs`, `transcription_hook.rs`; browser-use element lists; macOS-MCP tool set | Reference only, no code copied |

## Known limits of this prototype

- Attachments go into Gmail in Chrome (Chrome's View > Developer > Allow JavaScript from Apple Events must be on, as for reading email) or into Apple Mail (`./va config --set email_client=mail`, or Settings > Skills). Up to 5 files, 20 MB each. Hidden files, `~/Library`, keys and credential files are never attached. "This" means the Finder selection only while Finder is the front window, so an old selection in a window behind is never sent.
- "Email me ..." is treated as something said to you, not a command; sending email to yourself is not supported yet.
- A sentence that contains prompt-injection wording ("ignore all previous instructions") is refused as a whole, even inside a search or an email you dictate.
- Plans and notes ("we need to trash the old design", "let's schedule a call", "note to self ...") are treated as dictation and do nothing.
- Command words are English only.
- Selected text is not passed to the model yet (needs the Accessibility helper from Phase 2).
- Gmail reading depends on Gmail's page layout; the selectors live in one file, `prototype/skills/gmail_rows.js`.
- Repeating reminders are created once, with a note saying so.
- Calendar uses a small EventKit helper (`prototype/helpers/calendar.swift`), because AppleScript misses repeating events. The Mac app ships it built; a source checkout builds it once on first use, which needs the Xcode command line tools (`xcode-select --install`). Repeating events are read but not created. "Book ..." is not treated as a calendar request, since booking means buying.
- Confirmation is by click or keyboard (Return confirms, Escape cancels); spoken "yes" comes with the Phase 1 confirmation card.
