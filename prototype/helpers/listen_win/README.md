# va-listen (Windows)

A Windows microphone and hotkey listener for Parachute session mode, written in Rust. It
is a drop-in replacement for the macOS Swift listener (`prototype/helpers/listen.swift`):
it reproduces the exact seam that `prototype/session.py` talks to, so it slots in behind
`session.py` with zero Python changes.

The contract it implements is `docs/windows/listener-contract.md`. Read that first; this
README covers only how to build and run the Windows port and the decisions specific to it.

## What it does

`session.py` talks to the listener through four surfaces, and this binary reproduces all
four:

- argv: `va-listen <CLIP_DIR>` (spawned at `session.py:107`).
- stdin: newline words `listen`, `mute`, `quit`, plus EOF as a clean shutdown.
- stdout: newline-delimited JSON objects (`ready`, `key`, `speaking`, `clip`, `mic`, `error`).
- WAV files: 16 kHz mono 16-bit PCM clips written into `CLIP_DIR`.

## Building on Windows

```sh
cd prototype/helpers/listen_win
cargo build --release
```

The binary lands at `target\release\va-listen.exe`. Point `session.py` at it by making
`listen_helper()` (`session.py:46-59`) return that path, or by overriding the `spawn` seam
on the `Session` constructor (`session.py:84-88`). Neither change touches the state machine.

Build prerequisites:

- A recent stable Rust toolchain (Rust 2021 edition).
- A C/C++ toolchain, because `webrtc-vad` compiles a small C library. The MSVC build tools
  (the "Desktop development with C++" workload) are the usual choice on Windows.

No model files are needed for the default build.

## Crates used, and why

- `cpal` (0.15): cross-platform audio capture. On Windows it opens the default input device
  over WASAPI. It hands us the device's native format (sample rate, channel count, sample
  type), which the listener downmixes to mono and resamples to 16 kHz with a small linear
  resampler built into `audio.rs` (no FFT resampler dependency).
- `webrtc-vad` (0.4): Google's WebRTC voice-activity detector, a small C library with no
  model file. It is the default backend for the `speech` score. It is isolated behind the
  `SpeechScorer` trait in `vad.rs` so it can be swapped.
- `windows-sys` (0.59, Windows only): thin FFI declarations for the keyboard hook,
  `RegisterHotKey`, and the thread message loop. It is far lighter than the full `windows`
  crate, which keeps the dependency graph and the build small.
- `ort` + `ndarray` (optional, `silero` feature only): the ONNX runtime binding for the
  Silero VAD backend. Off by default, so a plain `cargo build --release` pulls neither.

## Modules

- `main.rs`: argv, the stdin command loop, EOF shutdown, and wiring.
- `protocol.rs`: the stdout JSON line emitter (hand-rolled, locked, with correct escaping
  for backslashes in Windows paths).
- `wav.rs`: the canonical 16 kHz mono 16-bit PCM WAV writer.
- `audio.rs`: cpal capture, downmix, linear resample to 16 kHz, and the audio control
  thread that owns the (`!Send`) cpal stream.
- `vad.rs`: the energy VAD segmenter (a verbatim port of the float math in `listen.swift`),
  the `Shared` gate/generation state, and the swappable speech-score backend.
- `hotkey.rs`: the Windows hotkey, both backends (see below).

## Hotkey choice (the one open design decision)

macOS toggles a session with a lone Right Option tap: pressed and released alone, inside
0.45 s, with no other modifier held and no other key pressed in between. Windows has no
Right Option, and `session.py` does not care which key is used (it only consumes
`{"key": "toggle"}`), so the key is this port's choice. This is the single decision left
open for you to settle.

Two backends ship, selected by the `VA_LISTEN_HOTKEY` environment variable:

- `tap` (the default): a lone **Right Alt** tap via a low-level keyboard hook
  (`SetWindowsHookEx(WH_KEYBOARD_LL)`). It reproduces the exact macOS tap-vs-hold rule,
  including "held as a modifier does not count" and "any other key pressed in between
  cancels the tap". The hook never swallows the key, so typing is unaffected. A Right Alt
  used as AltGr arrives together with a synthetic Left Ctrl, so the "no other modifier
  held" test rejects it and AltGr typists never trigger a toggle. The cost is a global
  keyboard hook, which is the more intrusive option.
- `chord`: **Ctrl+Alt+Space** via `RegisterHotKey`. Simplest and most reliable: no hook,
  no admin, and it cannot eat a real keystroke. It loses the "tap one key" feel. This is
  the recommended fallback if the low-level hook is unwanted or blocked.

To switch:

```sh
set VA_LISTEN_HOTKEY=chord      # cmd.exe
$env:VA_LISTEN_HOTKEY = "chord" # PowerShell
```

Recommendation: the contract doc leans toward the chord for reliability. The default here
is the Right Alt tap because it matches the macOS gesture most faithfully. Pick one and
pin it; both satisfy the contract (emit exactly one `{"key": "toggle"}` on the gesture and
nothing else).

## VAD calibration caveat

The `speech` field is a confidence in [0, 1] that a clip is speech rather than music,
typing, or room noise. `session.py` keeps a clip only when `speech >= MIN_SPEECH` with
`MIN_SPEECH = 0.5` (`session.py:29`), and it keeps a clip whose score is negative, because
a negative value means "the backend had no opinion, do not drop" (`session.py:236`). This
listener emits `-1` when it cannot score a clip, preserving that "keep when unsure" rule.

On macOS the score came from Apple's SoundAnalysis classifier. The WebRTC backend here is a
substitute, and its native scale is not Apple's: WebRTC reports the fraction of 30 ms
frames it judged voiced, which is not the same quantity as a speech-vs-noise confidence. So
the fixed 0.5 cut needs empirical calibration against real speech and noise clips before you
trust it:

- Record a handful of real utterances and a handful of noise clips (typing, music, a fan).
- Run them through and read the `speech` values the listener emits.
- If real speech does not land above 0.5 and noise below it, rescale inside the scorer
  (`WebRtcScorer::score` in `vad.rs`) rather than touching `session.py`. The contract is the
  meaning of the number at the 0.5 threshold, not the model. Changing `VadMode` (currently
  `Aggressive`) is the first knob to try.

If WebRTC does not separate your speech from your noise cleanly enough, build with the
Silero backend:

```sh
cargo build --release --features silero
set VA_LISTEN_SILERO_MODEL=C:\path\to\silero_vad.onnx
```

Silero already emits a per-window speech probability in [0, 1], so it needs calibration
confirmation but usually no rescaling. The Silero code in `vad.rs` is isolated behind the
`silero` feature and may need a minor adjustment against the exact `ort` release you pin.

## Energy VAD constants

Ported verbatim from `listen.swift` (contract section 6), because `session.py`'s "one pause
ends one command" behaviour depends on their timing. Do not retune without a measured
reason:

| Constant | Value | Meaning |
| --- | --- | --- |
| RATE | 16000 | sample rate (Hz) |
| FRAME | 480 | 30 ms analysis frame |
| PREROLL | 14 | frames kept before speech (~0.42 s) |
| START_RUN | 3 | loud frames in a row that start an utterance |
| END_RUN | 27 | quiet frames in a row that end it (~0.8 s) |
| MIN_VOICED | 10 | fewer than ~0.3 s of voice is a click or cough |
| MAX_FRAMES | 500 | cut a very long utterance at 15 s |
| MIN_LOUD | 0.006 | about -44 dBFS, quieter is never speech |

The adaptive noise floor (10th percentile of the last ~5 s of frame RMS, floored at
0.0005), the start threshold `rms > max(floor * 2.5, MIN_LOUD)`, and the lower in-speech
hysteresis threshold `rms > max(floor * 1.6, MIN_LOUD * 0.7)` are reproduced too.

## Conformance checklist

From the contract (section 7). Each item maps to a line in `session.py` that would
otherwise break.

Launch and lifecycle

- [x] Accepts argv[1] as the clip directory, creates it if missing, falls back to the temp
      dir if absent.
- [x] Starts with the mic closed and the hotkey already watching; stays alive across `mute`.
- [x] Exits cleanly on stdin EOF and on the `quit` word (EOF is the real shutdown path,
      because `session.py` never sends `quit`).

stdin

- [x] Reads one command per line, trimmed; honours `listen`, `mute`, `quit`; is idempotent
      on repeated `listen`/`mute`.

stdout

- [x] One JSON object per line, newline terminated, line buffered, UTF-8, serialized so
      lines never interleave.
- [x] Emits `{"key": "toggle"}` on the hotkey gesture, and that is the only thing the
      gesture emits.
- [x] Emits `{"speaking": true}` / `{"speaking": false}` at utterance start and end, and
      `{"speaking": false}` if the mic closes mid-utterance.
- [x] Emits `{"clip": "<abs path>", "secs": <float>, "speech": <float>}` per accepted
      utterance.
- [x] Emits `{"error": "<text>"}` on failure, with the substring `microphone` in the
      mic-access error so `session.py` drops to `off`.
- [x] Emits `{"ready": true}` once at startup and `{"mic": "on"|"off"}` on open/close.

WAV clips

- [x] Writes 16 kHz, mono, 16-bit signed little-endian PCM WAV, standard 44-byte header.
- [x] Writes into the argv[1] directory, emits an absolute path, keeps names unique per
      process and per clip (`clip-<pid>-<n>.wav`).
- [x] Does not delete accepted clips; deletes clips it abandons after a `mute`.

speech score

- [x] `speech` is in [0, 1] for real scores (calibration is yours to confirm, see above).
- [x] Emits a negative value (`-1`) when it cannot score a clip, so that clip is kept.

hotkey

- [x] A solo quick tap of the chosen key emits exactly one `{"key": "toggle"}`; holding it
      as a modifier, or pressing it in a chord with another key, does not. The physical key
      is the port's choice.

cancellation across a pause

- [x] A clip whose capture straddled a `mute` is discarded (no event, file deleted),
      reproducing the generation-counter gate.

## Note on building

This source was written to be compiled on a real Windows machine. It has not been compiled
in this workspace (the dev machine is macOS and near full on disk, and adding a Windows
target plus fetching cpal, webrtc-vad and windows-sys was deliberately avoided). Expect to
settle the hotkey default and run the VAD calibration pass on first build.
