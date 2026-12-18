# Mac app: structure and server contract

The Mac app is a thin native shell (Tauri 2, in `app/`) around the same local
server the command line uses. The shell owns the menu bar icon and the windows;
every window shows a page that the local server serves from
`prototype/web/app/`. Pages talk to the server with `fetch` on the same origin
(`http://127.0.0.1:8765`), so they also work in a normal browser for
development (`./va serve --dry-run`, then open `http://127.0.0.1:8765/app/popover.html`).

```
Voice Agent.app
  Contents/MacOS/voice-agent          Tauri shell (Rust): tray icon, windows, starts and stops the server
  Contents/MacOS/voice-agent-server   the Python server, frozen with PyInstaller (`serve --app`)
  Contents/MacOS/va-mac-cua           mac-cua (Apache-2.0), frozen with Python 3.13; the server starts it
                                      for app control and talks MCP to it over stdin and stdout
  Contents/Resources/licenses/mac-cua its LICENSE and SOURCE.md (commit, our patch)
  .../prototype/bin/va-listen         session listener (Swift, ours): mic, pause detection,
                                      speech score, Right Option tap; bundled inside the server
```

`app/build-server.sh` builds both binaries (mac-cua through `app/build-mac-cua.sh`, which
needs `uv`). The server looks for mac-cua in this order: config `ui.mac_cua`, `$VA_MAC_CUA`
(either a mac-cua checkout with a `.venv`, or a binary), `va-mac-cua` next to the frozen
server, then `references/mac-cua` in a development checkout.

## Windows

| Name | Page | Size | Behaviour |
| --- | --- | --- | --- |
| popover | `/app/popover.html` | 380 x 600 | Opens under the menu bar icon on click, hides when it loses focus |
| onboarding | `/app/onboarding.html` | 820 x 640 | Opens on first launch until onboarding is done |
| settings | `/app/settings.html` | 1040 x 700 | Opened from the popover or the tray menu |
| pill | `/app/pill.html` | 560 x 96 | Bottom centre, transparent, always on top, ignores the mouse. Shown while `phase` is not `idle` and there is no prompt |
| confirm | `/app/confirm.html` | 460 x 620 | Top right, always on top, takes focus. Shown while `prompt` is not null |
| orb | `/app/orb.html` | 560 x 56 | Top centre under the menu bar, always on top, never takes focus, clickable. Shown while `session.state` is not `off`; has pause/play and stop |

The shell polls `GET /api/ui` every 250 ms and shows or hides `pill` and
`confirm` itself. Pages may also call these shell commands when
`window.__TAURI__` exists (they must degrade gracefully when it does not):

```js
window.__TAURI__.core.invoke("open_window", { name: "settings" })   // popover, onboarding, settings
window.__TAURI__.core.invoke("close_window", { name: "popover" })
window.__TAURI__.core.invoke("quit_app")
```

## Server endpoints for the app

All JSON. POST bodies need `Content-Type: application/json`. Existing endpoints
(`/api/state`, `/api/models/use`, `/api/models/remove`, `/api/try`,
`/api/memory`, `/api/memory/add`, `/api/memory/forget`, `/api/memory/enabled`)
are unchanged.

### `GET /api/ui`: what is happening right now

```json
{
  "seq": 42,
  "phase": "idle | working | done | error | cancelled",
  "utterance": "trash the dmg files in my downloads",
  "message": "Moved 14 files to Trash.",
  "cloud": "",
  "paused": false,
  "prompt": null,
  "session": { "state": "off | listening | paused", "speaking": false, "heard": "open calculator", "error": "" }
}
```

`session` is absent when session mode is off (not macOS, dry run, or
`session.enabled: false` in config).

`done`, `error` and `cancelled` fall back to `idle` about 4 seconds after they
are set. `cloud` is the cloud host (for example `openrouter.ai`) when a cloud
model is in use, else empty. `seq` changes on every update.

`prompt` is set while the agent waits for the user:

```json
{
  "id": "p_3f2a", "kind": "confirm", "tool": "trash_files",
  "title": "Move 14 files to Trash?",
  "summary": "Move 14 files to the Trash: Docker.dmg, ...",
  "confirm_label": "Move to Trash",
  "default": "cancel",
  "items": ["~/Downloads/Docker.dmg", "~/Downloads/GoogleChrome.dmg"],
  "fields": [{"name": "paths", "label": "Files", "value": ["~/Downloads/Docker.dmg"], "multiline": true}],
  "expires_at": 1797534000.0
}
```

```json
{ "id": "p_9c1b", "kind": "choose", "title": "Which Alex?", "options": ["Alex Kim", "Alex Rivera"], "expires_at": 1797534000.0 }
```

### `POST /api/ui/answer`

```json
{ "id": "p_3f2a", "answer": "confirm", "fields": { "paths": ["~/Downloads/Docker.dmg"] } }
{ "id": "p_3f2a", "answer": "cancel" }
{ "id": "p_9c1b", "choice": "Alex Kim" }
```

`fields` is optional; when given, those values replace the arguments that run.
A prompt that is not answered by `expires_at` counts as Cancel.

### `GET /api/activity`

Newest first, this session only, at most 30:

```json
{ "items": [ { "id": "a_12", "ts": 1797533900.0, "title": "Moved 14 files to Trash",
               "detail": "trash the dmg files in my downloads", "kind": "files",
               "undo": true, "memory_id": null } ] }
```

`kind` is one of `files`, `memory`, `mail`, `reminder`, `app`, `search`, `other`, `error`.
`undo` is true only on the newest undoable item. `memory_id` is set on a
"Remembered ..." item so the popover can offer Forget.

### `POST /api/session`

```json
{ "action": "start | stop | pause | resume | toggle" }   -> the session snapshot
```

409 when there is no session. A session works like this: `va-listen` keeps the mic
closed until a session starts. While listening it cuts speech at each pause
(about 0.8 s), scores each clip with Apple's sound classifier so a door or music
is dropped, and the server transcribes the clip with the Handy CLI
(`--transcribe-file`). Each clip is one request. Requests that arrive while one is
running wait their turn; "stop" or "cancel" stops the running one. A request
within three minutes of the last one gets the last few turns as context, so "make
it shorter" works. Spoken yes/no or a name answers an open confirm or choose card.
"pause" and "stop listening" control the session itself. Clips are deleted after
transcription; nothing is recorded outside a session.

### `POST /api/undo`, `POST /api/pause`, `POST /api/config`

```json
POST /api/undo   {}                       -> { "ok": true, "message": "Put 14 files back." }
POST /api/pause  { "paused": true }       -> { "ok": true, "paused": true }
POST /api/config { "log_transcripts": false } -> { "ok": true }
```

While paused, commands from Handy are ignored (dictation is unaffected).
`/api/config` accepts only `log_transcripts` and `confirm_timeout_s` (15 to 300).

### Onboarding

`GET /api/onboarding`:

```json
{
  "done": false,
  "ram_gb": 32, "recommended": "qwen3:8b",
  "handy": { "installed": true, "running": true, "version": "0.10.3", "connected": false,
             "session_key": "option_right",
             "command_hotkey": "option+shift+space", "dictation_hotkey": "shift_left+space" },
  "ollama": { "installed": true, "running": true },
  "brain": { "model": "qwen3:4b-instruct", "cloud": "" },
  "models": [ ...same as /api/state... ], "downloads": { ...same as /api/state... }
}
```

```json
POST /api/onboarding/connect-handy {}                      -> { "ok": true, "message": "Connected. Handy restarted." }
POST /api/onboarding/open { "target": "accessibility" }    -> { "ok": true }
POST /api/onboarding/permissions {}                        -> { "ok": true, "results": [ { "name": "Contacts", "ok": true, "detail": "" } ] }
POST /api/onboarding/done {}                               -> { "ok": true }
```

`target` is one of `accessibility`, `microphone`, `automation`, `contacts`,
`reminders`, `handy`, `handy-download`, `ollama-download`.

## Look

The design is the canvas "Voice Agent: interface design". Dark graphite
(`#121419` ground, `#1A1D24` surfaces, `#2A2E37` lines), one mint accent
(`#6EE7C5`), amber `#F5C26B` for "needs your OK", text `#F3F4F6` / `#A6ADBB` /
`#8A92A1`. System fonts only (`-apple-system`, SF Pro): the app makes no
network requests of its own.
