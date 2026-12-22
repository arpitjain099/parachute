# Windows listener contract

The contract a future Windows microphone + hotkey listener must satisfy to drop in behind the
Python session state machine with zero Python changes, replacing the macOS Swift listener.

This is reverse-engineered from the two files that define the seam:

- `prototype/helpers/listen.swift` (the macOS listener, `va-listen`), 352 lines.
- `prototype/session.py` (the state machine that spawns it and parses its output).

The rule for the port is simple: `session.py` talks to the listener only through an argv, a
stdin word stream, a stdout JSON line stream, and WAV files on disk. A Rust or C# process that
reproduces exactly those four surfaces is a drop-in. Nothing in `session.py` knows the listener
is Swift, and the two seams that reach it (`listen_helper()` `session.py:46-59` and the spawn in
`_spawn` `session.py:104-108`) are already injectable through the `Session` constructor
(`session.py:84-86`), so a test or a platform switch can swap the process without touching the
state machine.

Every claim below cites `file:line`. Where the brief and the code disagree, the code wins and
the discrepancy is called out.

---

## 1. Launch, lifecycle, shutdown

### How it is started

`session.py` starts the listener in `Session._spawn` (`session.py:104-108`):

```python
def _spawn(self) -> Any:
    CLIP_DIR.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    return subprocess.Popen([str(listen_helper()), str(CLIP_DIR)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            bufsize=1, env=env)
```

| Property | Value | Source |
| --- | --- | --- |
| argv[0] | path to the listener binary | `session.py:107`, resolved by `listen_helper()` `session.py:46-59` |
| argv[1] | `CLIP_DIR`, an absolute path where clips are written | `session.py:107`; `CLIP_DIR = STATE_DIR / "clips"` `session.py:27` |
| stdin | a pipe, text mode, line buffered (`bufsize=1`) | `session.py:107-108` |
| stdout | a pipe, text mode, line buffered | `session.py:107-108` |
| stderr | discarded (`subprocess.DEVNULL`) | `session.py:108` |
| env | a full copy of the server's environment | `session.py:106-107` |
| cwd | not set, so inherited from the server; irrelevant because clip paths are absolute | `session.py:104-108` |

The macOS listener reads argv[1] as the clip directory and falls back to the temp dir if it is
missing (`listen.swift:36`), then creates it (`listen.swift:37`). The Windows listener must do
the same: treat argv[1] as the directory to write clips into, and create it if absent. In
practice `session.py` has already created it (`session.py:105`).

`listen_helper()` (`session.py:46-59`) chooses a bundled binary (`bin/va-listen`,
`session.py:25`) or compiles the Swift source once into `STATE_DIR/bin/va-listen`. On Windows
this function is one of the swap points: it must return the path to the Windows listener
executable. The spawn seam `self.spawn` defaults to `self._spawn` but can be replaced through the
constructor (`session.py:84, 88`), so the cleanest port overrides `spawn`, or reimplements
`listen_helper()`, without editing `_spawn`.

### Process lifetime

The listener is long lived and starts with the mic closed. `ensure()` (`session.py:110-122`)
spawns it once and leaves it running across sessions; it also starts the stdout reader thread
(`session.py:120`) and the idle watchdog (`session.py:121`). The hotkey watch runs the whole
time the process is alive, even when the session state is `off`. Opening and closing the mic is
done with stdin words inside the one long lived process, not by respawning.

The macOS listener prints `{"ready": true}` once, after it has installed the hotkey monitor and
before entering its run loop (`listen.swift:334, 351`), with the mic still closed.

### How it is stopped

There is no explicit quit path in `session.py`. `stop()` and `pause()` send only `mute`
(`session.py:165, 175`); nothing in `session.py` writes the word `quit` or kills the process.
The listener is expected to keep running after `mute`, with the hotkey still watched.

The macOS listener therefore has two ways to exit, and the Windows listener must reproduce both:

1. The stdin word `quit`: `mic.stop()` then `exit(0)` (`listen.swift:343`).
2. End of stdin (the pipe closes because the server went away): stop the mic and `exit(0)`
   (`listen.swift:337, 348`). This is the path `session.py` actually relies on at shutdown, so a
   Windows listener that does not exit on stdin EOF will leak a process.

If the listener dies on its own, the reader loop ends; the reader that owns the live process
then sets the state to `off` and surfaces "The listener stopped. Start the session again."
(`session.py:134-144`).

---

## 2. stdin command protocol

One command per line, trimmed of surrounding whitespace (`listen.swift:338`). The macOS listener
accepts exactly three words (`listen.swift:340-345`):

| Command | Effect in the listener | When `session.py` sends it |
| --- | --- | --- |
| `listen` | open the mic, start VAD and scoring (`mic.start()` `listen.swift:341`) | `start()` `session.py:157`, `resume()` `session.py:189` |
| `mute` | close the mic, stop VAD, void pending clips (`mic.stop()` `listen.swift:342`) | `stop()` `session.py:165`, `pause()` `session.py:175` |
| `quit` | close the mic, then exit the process (`listen.swift:343`) | never sent by `session.py` (see section 1) |

Any other word makes the macOS listener emit `{"error": "unknown command <cmd>"}`
(`listen.swift:344`). `session.py` sends words through `_send` (`session.py:124-132`), which
writes `word + "\n"` and flushes, and silently no-ops if the process is gone.

A Windows listener must accept `listen`, `mute`, and `quit` with these exact meanings, must be
idempotent (a second `listen` while already listening, or `mute` while already muted, must be
harmless, matching the `if on { return }` and `if !on { return }` guards at `listen.swift:194,
223`), and must treat stdin EOF as a clean shutdown.

---

## 3. stdout event protocol

One JSON object per line, flushed per line. The macOS listener sets line buffering with
`setvbuf(stdout, nil, _IOLBF, 0)` (`listen.swift:26`) and prints one whole serialized object at a
time under a lock so lines from different threads never interleave (`listen.swift:30-34`). The
Windows listener must emit newline terminated, line buffered, UTF-8 JSON, one object per line,
and must serialize writes so no two objects share a line.

`session.py` reads the stream line by line and `json.loads` each line, skipping any line that
does not parse (`session.py:134-139`). It dispatches in `on_event` (`session.py:217-229`).

### Every event type

| Event | Exact shape | Value types | Emitted when | Source | Consumed by |
| --- | --- | --- | --- | --- | --- |
| ready | `{"ready": true}` | bool | once at startup, mic still closed | `listen.swift:351` | ignored by `session.py` (no branch matches) |
| toggle | `{"key": "toggle"}` | string | Right Option tapped alone (section 5) | `listen.swift:320` | `on_event` -> `self.toggle()` `session.py:218-219` |
| mic on | `{"mic": "on"}` | string enum on/off | after the engine starts on `listen` | `listen.swift:215` | ignored by `session.py` |
| mic off | `{"mic": "off"}` | string enum on/off | after the mic closes on `mute`/`quit` | `listen.swift:238` | ignored by `session.py` |
| speaking start | `{"speaking": true}` | bool | VAD decides an utterance started | `listen.swift:126` | sets `self.speaking` `session.py:220-223` |
| speaking stop | `{"speaking": false}` | bool | utterance ended, or mic closed mid-utterance | `listen.swift:138, 235` | sets `self.speaking` `session.py:220-223` |
| clip | `{"clip": "<abs path>", "secs": <float>, "speech": <float>}` | string, double, double | a saved utterance, ~0.7 s after the cut (section 4) | `listen.swift:171` | spawns `on_clip` `session.py:224-225` |
| error | `{"error": "<text>"}` | string | mic open failure, save failure, unknown command | `listen.swift:175, 198, 218, 344` | sets `self.error` `session.py:226-229` |

Notes that matter for a faithful port:

- `{"ready": true}` and `{"mic": ...}` are emitted by the macOS listener but no branch in
  `on_event` (`session.py:217-229`) reads them. They are informational. A drop-in should still
  emit them (cheap, and useful for logs and for a future UI), but functional conformance does not
  require `session.py` to act on them. Everything the state machine actually keys on is `key`,
  `speaking`, `clip`, and `error`.
- The error text is matched loosely: if the state is not `off` and the word `microphone` appears
  anywhere in the error string, `session.py` forces the state to `off` (`session.py:227-229`).
  The macOS "no microphone" message contains that word (`listen.swift:198`). A Windows listener
  that wants the same "mic denied kicks us out of the session" behaviour must include the
  substring `microphone` in its mic-access error text.
- There is also a debug-only line `{"rms": .., "floor": .., "in": ..}` emitted when the env var
  `VA_LISTEN_DEBUG` is set (`listen.swift:111`). It is not part of the contract; `session.py`
  ignores it. A Windows port may skip it.

### Worked timeline: one utterance

A session is live (`listen` already sent, mic on). The user says "open Notepad", pauses, says
nothing more.

```
->  stdin: listen                       # session.start() / resume(), session.py:157/189
<-  {"mic": "on"}                        # listen.swift:215, mic opened (ignored by session.py)
    ... ~0.4 s of room learning only, warm < 14 frames (listen.swift:113) ...
<-  {"speaking": true}                   # 3 loud frames in a row, listen.swift:119-126
    ... user speaks "open Notepad" ...
<-  {"speaking": false}                  # 27 quiet frames (~0.8 s) end it, listen.swift:133-138
    ... clip written to disk now; emit is delayed ~0.7 s so the classifier can score the tail ...
<-  {"clip": "/Users/.../clips/clip-5123-1.wav", "secs": 1.4, "speech": 0.93}
                                          # listen.swift:165-171
```

On receiving the clip event, `session.py` (`on_clip` `session.py:231-248`) acquires the
one-at-a-time semaphore (`session.py:100`), checks the state is still `listening`, applies the
`MIN_SPEECH` gate (section 4), transcribes the WAV, deletes the file, and hands the text to the
agent. The `{"speaking": ...}` pair only updates a UI flag and the idle timer
(`session.py:220-223`); the real work is driven entirely by the `clip` event.

---

## 4. WAV clip contract and the speech score

### File format

The macOS listener writes a canonical 44-byte-header PCM WAV (`listen.swift:143-158`):

| Field | Value | Source |
| --- | --- | --- |
| Container | RIFF / WAVE | `listen.swift:156` |
| Encoding | PCM integer (format tag 1) | `listen.swift:157` (`u16(1)`) |
| Channels | 1 (mono) | `listen.swift:157` (`u16(1)`) |
| Sample rate | 16000 Hz | `RATE = 16000.0` `listen.swift:39`, written at `listen.swift:157` |
| Byte rate | 32000 (`RATE * 2`) | `listen.swift:157` |
| Block align | 2 | `listen.swift:157` |
| Bits per sample | 16 | `listen.swift:157` |
| Samples | signed 16-bit little-endian, clamped to [-1, 1] then scaled by 32767 | `listen.swift:149` |

So: 16 kHz, mono, 16-bit signed little-endian PCM, standard WAV. The Windows listener must write
exactly this, because the downstream transcriber (`handy_transcribe` `session.py:62-73`, or any
replacement injected via the `transcribe` seam `session.py:85, 89`) reads these files directly.

### Filename and path convention

```
<CLIP_DIR>/clip-<pid>-<n>.wav
```

where `<pid>` is the listener's process id and `<n>` is a per-process counter that starts at 1
and increments for each saved clip (`listen.swift:144-145`). The pid keeps names unique across
restarts; the counter keeps them unique within one run. The path emitted in the `clip` event is
absolute (`url.path`, `listen.swift:171`), and `session.py` passes it straight to the
transcriber and then to `os.unlink` (`session.py:239, 245`), so the Windows listener must emit a
real absolute path inside the `CLIP_DIR` it was given in argv[1]. The exact `clip-<pid>-<n>.wav`
spelling is not parsed by `session.py` (it only opens and deletes the path it was handed), so a
Windows listener may keep or vary the stem, but keeping it uniquely named per process and per
clip is required to avoid collisions and races.

`session.py` deletes each clip after transcription in a `finally` block (`session.py:243-247`),
so the listener does not clean up accepted clips. The listener does delete clips it decides to
abandon (see "late emit" below).

### The "speech" score and the MIN_SPEECH gate

The `speech` field is a confidence in [0, 1] that the clip is speech rather than music, typing,
or background noise. On macOS it comes from Apple's on-device `SoundAnalysis`
`SNClassifySoundRequest` (classifier `version1`, overlap factor 0.5, `listen.swift:204-206`),
which produces a per-window "speech" confidence (`listen.swift:55-62`). The listener reduces the
windows overlapping the clip's time span to a single number (`SpeechScore.score`
`listen.swift:66-71`):

```
score = 0.5 * max(window confidences) + 0.5 * mean(window confidences)
```

over the windows whose range intersects `[a + 0.2, b - 0.2]` seconds of the clip. If no window
has arrived for that span, `score` returns nil and the listener emits `speech` as `-1`
(`listen.swift:171`, `?? -1`).

`session.py` thresholds this in `on_clip` (`session.py:231-248`):

```python
if 0 <= speech < MIN_SPEECH:
    return  # music, typing, a door: not speech
```

with `MIN_SPEECH = 0.5` (`session.py:29`; note the brief cited `session.py:28`, the real line is
29). Two consequences the Windows port must preserve:

- A clip with `0 <= speech < 0.5` is dropped silently (not transcribed, file still deleted in the
  `finally`).
- A clip with `speech == -1` (classifier had nothing to say) is NOT dropped, because `-1` fails
  the `0 <= speech` test. It falls through to transcription. So `-1` means "unknown, keep it",
  not "reject it". A Windows VAD that cannot score a clip must emit `-1` (or any negative), not
  `0`, to match this "keep when unsure" behaviour.
- `speech >= 0.5` is kept. The value is read as `float(d.get("speech", -1))` (`session.py:225`),
  so a missing field also defaults to the keep-it sentinel.

### Late emit and cancellation

The clip event is deliberately delayed about 0.7 s after the cut so the classifier can score the
clip's tail (`listen.swift:165`). Before emitting, the listener checks the session is still the
same live one: it captures a generation counter `gen` at write time and only emits if
`mic.running && mic.gen == g`, otherwise it deletes the file and stays silent
(`listen.swift:166-172`). `gen` is bumped on every `mute` (`listen.swift:232`). This is what
stops a clip captured just before a pause from being transcribed after the user has paused or
stopped. A Windows listener must reproduce this: a clip whose capture straddled a `mute` must be
discarded (file deleted, no event), not emitted. `session.py` has its own second line of defence
(`on_clip` rechecks `state == "listening"` under a semaphore, `session.py:232-237`), but the
listener-side gate is part of the contract because it prevents the file and the event from ever
appearing.

---

## 5. Hotkey semantics (the tap-vs-hold distinction)

The macOS hotkey is a global monitor on `flagsChanged` and `keyDown` events
(`listen.swift:308-309`) watching key code 61, which is the Right Option key
(`listen.swift:314`). The logic (`listen.swift:312-322`):

```swift
if e.type == .keyDown { clean = false; return }        // any real key press cancels a pending tap
if e.keyCode != 61 { clean = false; return }           // not Right Option: cancel
if e.modifierFlags.contains(.option) {                 // Right Option went down
    downAt = e.timestamp
    clean = e.modifierFlags.intersection([.command, .control, .shift, .function]).isEmpty
} else if clean && e.timestamp - downAt < 0.45 {       // Right Option came back up, clean, fast
    clean = false
    emit(["key": "toggle"])
}
```

A `{"key": "toggle"}` fires only when all of these hold:

- the key pressed and released is Right Option (key code 61),
- no other modifier (Command, Control, Shift, Function) was held at press time,
- no other key was pressed between the down and the up (any `keyDown` sets `clean = false`),
- the press was released within 0.45 s.

So a quick solo tap of Right Option toggles the session on or off. Holding Right Option to type a
composed character (Option-e for an accent) does not toggle, because the hold exceeds 0.45 s or a
`keyDown` for the composed key arrives and clears `clean`. On the `session.py` side, the toggle
event drives `Session.toggle()` (`session.py:218-219, 193-197`): off becomes listening, anything
else becomes off.

### The Windows analogue (open choice to flag)

Windows has no "Right Option" key, and `session.py` does not care which physical key is used; it
only consumes `{"key": "toggle"}`. So the key choice is entirely inside the listener and is an
open decision for the port. Two shapes, with the tradeoff stated:

- A chord such as Ctrl+Alt+Space via `RegisterHotKey` (Win32). Simplest and most reliable, no
  low-level hook, no admin, no risk of eating a real keystroke. But it is a chord, not a lone
  modifier tap, so it loses the "tap one key" feel.
- A lone Right Alt (AltGr) tap, reproducing the tap-vs-hold rule, via a low-level keyboard hook
  `SetWindowsHookEx(WH_KEYBOARD_LL)`. This matches the macOS gesture (tap the modifier alone,
  release fast, nothing else pressed), including the "held as a modifier does not count" rule
  that `listen.swift:315-321` implements. The cost is a global keyboard hook, which is more
  intrusive and must be careful not to swallow AltGr for users who type with it.

Recommendation to flag, not settle here: default to a `RegisterHotKey` chord for reliability, and
offer the lone-tap hook as an opt-in that reproduces `listen.swift`'s exact tap gesture. Either
way the only hard requirement is that the chosen gesture emits `{"key": "toggle"}` and nothing
else, and that holding the key as a normal modifier does not emit it.

---

## 6. What the Windows port may substitute

The only piece of `listen.swift` with no portable equivalent is Apple's `SoundAnalysis` speech
classifier (`listen.swift:50-72, 204-207`). Everything else is plain float arithmetic (the
energy VAD, `listen.swift:76-178`) or standard audio and file work, and should be ported as is.

The classifier may be replaced with a local VAD or speech/noise classifier, for example
**Silero VAD** (a small ONNX model) or **WebRTC VAD**, as long as it produces the same numeric
contract for the `speech` field:

- range [0, 1], higher means more confident it is speech;
- a single scalar per clip (the reduction in `SpeechScore.score` `listen.swift:66-71` is one
  acceptable way to collapse per-window scores, but the port is free to produce the scalar
  however its chosen model works);
- emit `-1` (or any negative) when the model has no opinion for the clip, because `session.py`
  treats negative as "keep, do not drop" (`session.py:236`);
- it must be calibrated so that the existing `MIN_SPEECH = 0.5` cut (`session.py:29`) still
  separates speech from typing, music, and room noise. If the substitute's natural scale does not
  put real speech above 0.5 and noise below it, rescale inside the listener rather than touching
  `session.py`. The contract is the number's meaning at the 0.5 threshold, not the model.

The energy VAD constants should be ported verbatim unless there is a measured reason to retune
them, because `session.py`'s "one pause ends one command" behaviour depends on their timing:

| Constant | Value | Meaning | Source |
| --- | --- | --- | --- |
| RATE | 16000 | sample rate (Hz) | `listen.swift:39` |
| FRAME | 480 | 30 ms analysis frame | `listen.swift:40` |
| PREROLL | 14 | frames kept before speech (~0.42 s) so the first word is whole | `listen.swift:41` |
| START_RUN | 3 | loud frames in a row that start an utterance (~90 ms) | `listen.swift:42` |
| END_RUN | 27 | quiet frames in a row that end it (~0.8 s) | `listen.swift:43` |
| MIN_VOICED | 10 | fewer than ~0.3 s of voice is a click or cough, discard | `listen.swift:44` |
| MAX_FRAMES | 500 | cut a very long utterance at 15 s anyway | `listen.swift:45` |
| MIN_LOUD | 0.006 | about -44 dBFS, quieter than this is never speech | `listen.swift:46` |

The adaptive noise floor (10th percentile of the last ~5 s of frame RMS, floored at 0.0005,
`listen.swift:96-103`), the start threshold `rms > max(floor * 2.5, MIN_LOUD)`
(`listen.swift:115`), and the lower in-speech hysteresis threshold
`rms > max(floor * 1.6, MIN_LOUD * 0.7)` (`listen.swift:131`) are all part of "a pause ends a
command" and should be reproduced.

STT itself is out of scope for the listener: transcription lives behind the `transcribe` seam in
`session.py` (`session.py:62-73, 85, 89`), not in the listener. The listener's only job is to
produce correct WAV clips and correct `speech` scores. (The Windows STT choice, whisper.cpp or
faster-whisper over the same 16 kHz mono clips, is covered in `docs/WINDOWS-PORT.md` section 3,
not here.)

---

## 7. Conformance checklist

A Windows listener is a drop-in if every item below holds. Each maps to a line in `session.py`
that would otherwise break.

Launch and lifecycle

- [ ] Accepts argv[1] as the clip directory, creates it if missing, falls back sanely if absent
      (`session.py:107`, `listen.swift:36-37`).
- [ ] Starts with the mic closed and the hotkey already watching; stays alive across `mute`
      (`session.py:110-122`, `listen.swift:334, 351`).
- [ ] Exits cleanly on stdin EOF and on the `quit` word (`listen.swift:337, 343, 348`; relied on
      at shutdown because `session.py` never sends `quit`).

stdin

- [ ] Reads one command per line, trimmed; honours `listen`, `mute`, `quit` with the meanings in
      section 2; is idempotent on repeated `listen`/`mute` (`listen.swift:338-345, 194, 223`).

stdout

- [ ] Emits one JSON object per line, newline terminated, line buffered, UTF-8, writes
      serialized so lines never interleave (`listen.swift:26, 30-34`).
- [ ] Emits `{"key": "toggle"}` on the hotkey gesture, and that is the only thing the gesture
      emits (`session.py:218-219`, `listen.swift:320`).
- [ ] Emits `{"speaking": true}` and `{"speaking": false}` at utterance start and end, and
      `{"speaking": false}` if the mic closes mid-utterance (`listen.swift:126, 138, 235`;
      `session.py:220-223`).
- [ ] Emits `{"clip": "<abs path>", "secs": <float>, "speech": <float>}` per accepted utterance
      (`session.py:224-225`, `listen.swift:171`).
- [ ] Emits `{"error": "<text>"}` on failure, and includes the substring `microphone` in the
      mic-access error so `session.py` drops to `off` (`session.py:227-229`, `listen.swift:198`).
- [ ] Emits `{"ready": true}` once at startup and `{"mic": "on"|"off"}` on open/close
      (informational; `session.py` ignores them, but a faithful port emits them)
      (`listen.swift:215, 238, 351`).

WAV clips

- [ ] Writes 16 kHz, mono, 16-bit signed little-endian PCM WAV, standard header
      (`listen.swift:149, 156-158`).
- [ ] Writes into the argv[1] directory, emits an absolute path, keeps names unique per process
      and per clip (`listen.swift:144-145, 171`).
- [ ] Does not delete accepted clips (`session.py` deletes them, `session.py:243-247`); does
      delete clips it abandons after a `mute` (`listen.swift:166-172`).

speech score

- [ ] `speech` is in [0, 1] for real scores, with real speech calibrated above 0.5 and
      noise/typing/music below it, against the fixed `MIN_SPEECH = 0.5` cut (`session.py:29, 236`).
- [ ] Emits a negative value (the macOS listener uses `-1`) when it cannot score a clip, so that
      clip is kept, not dropped (`session.py:236`, `listen.swift:171`).

hotkey

- [ ] A solo quick tap of the chosen key emits exactly one `{"key": "toggle"}`; holding the key
      as a modifier, or pressing it in a chord with another key, does not
      (`listen.swift:312-321`). The physical key is the port's choice (section 5).

cancellation across a pause

- [ ] A clip whose capture straddled a `mute` is discarded (no event, file deleted), reproducing
      the generation-counter gate (`listen.swift:166-172, 232`).
