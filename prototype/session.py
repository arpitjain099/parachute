"""Session mode: start once, then just talk. Every pause ends one command.

The microphone side lives in a small native helper (helpers/listen.swift): it watches for a
Right Option tap, opens the mic only while a session listens, cuts speech at pauses and scores
each clip with Apple's on-device sound classifier. Each clip is transcribed with Handy's own
model (Handy's --transcribe-file), checked, and handed to the agent like a typed command.

States: off (mic closed), listening, paused (mic closed, the conversation is kept).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import STATE_DIR
from .platform_api import IS_WINDOWS

LISTEN_SRC = Path(__file__).parent / "helpers" / "listen.swift"
LISTEN_BUNDLED = Path(__file__).parent / "bin" / "va-listen"
# Windows listener: the Rust crate under helpers/listen_win, bundled as va-listen.exe.
LISTEN_WIN_SRC = Path(__file__).parent / "helpers" / "listen_win"
LISTEN_BUNDLED_WIN = Path(__file__).parent / "bin" / "va-listen.exe"
HANDY_BIN = Path("/Applications/Handy.app/Contents/MacOS/handy")
CLIP_DIR = STATE_DIR / "clips"

MIN_SPEECH = 0.5          # Apple's classifier: below this a clip is noise, music or typing
IDLE_END_S = 300          # a session nobody has spoken to for 5 minutes ends by itself
FOLLOW_UP_S = 180         # earlier turns count as context this long
MAX_TURNS = 4

# Said on its own, these are noise, not commands.
FILLERS = {"um", "uh", "hmm", "mm", "mhm", "ah", "oh", "uh huh", "huh", "okay", "ok", "so", "yeah", "you",
           "the", "a", "and", "i", "hm", "bye", "hi", "hello"}
YES = re.compile(r"^(?:yes|yeah|yep|yup|sure|ok(?:ay)?|go ahead|do it|send it|confirm|approve|sounds good|"
                 r"go for it|that's right|correct|please do|yes please|yes go ahead)\b", re.I)
NO = re.compile(r"^(?:no|nope|cancel|stop|don't|do not|wait|hold on|never ?mind|not that)\b", re.I)
STOP_SESSION = re.compile(r"^(?:stop listening|end (?:the )?session|that's all|goodbye|go to sleep|"
                          r"stop the session|we're done|i'm done)[.!]?$", re.I)
PAUSE_SESSION = re.compile(r"^(?:pause|pause listening|stop listening for a (?:sec|second|moment|bit)|"
                           r"mute|be quiet)[.!]?$", re.I)


def listen_helper() -> Path:
    """The listener: bundled in the app, or compiled once from source in a checkout."""
    if IS_WINDOWS:
        return _listen_helper_win()
    if LISTEN_BUNDLED.is_file():
        return LISTEN_BUNDLED
    built = STATE_DIR / "bin" / "va-listen"
    if built.is_file() and built.stat().st_mtime >= LISTEN_SRC.stat().st_mtime:
        return built
    if not shutil.which("swiftc"):
        raise RuntimeError("Session mode needs the Xcode command line tools once: run xcode-select --install")
    built.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["swiftc", "-O", "-o", str(built), str(LISTEN_SRC)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError("couldn't build the listener: " + r.stderr.strip()[-300:])
    return built


def _listen_helper_win() -> Path:
    """The Windows listener: the bundled va-listen.exe, or built once from the Rust crate
    under helpers/listen_win in a checkout (needs the Rust toolchain)."""
    if LISTEN_BUNDLED_WIN.is_file():
        return LISTEN_BUNDLED_WIN
    built = STATE_DIR / "bin" / "va-listen.exe"
    manifest = LISTEN_WIN_SRC / "Cargo.toml"
    if built.is_file() and manifest.is_file() and built.stat().st_mtime >= manifest.stat().st_mtime:
        return built
    if not shutil.which("cargo"):
        raise RuntimeError("Session mode needs the Rust toolchain once to build the listener: "
                           "install from https://rustup.rs and run again.")
    built.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["cargo", "build", "--release", "--manifest-path", str(manifest)],
                       capture_output=True, text=True, timeout=1200)
    if r.returncode != 0:
        raise RuntimeError("couldn't build the listener: " + r.stderr.strip()[-300:])
    out = LISTEN_WIN_SRC / "target" / "release" / "va-listen.exe"
    if not out.is_file():
        raise RuntimeError("the listener built but va-listen.exe was not where cargo should place it")
    shutil.copy2(out, built)
    return built


def handy_transcribe(path: str, timeout: float = 30) -> str:
    """One clip through Handy's selected model (Parakeet or Whisper), headless."""
    if not HANDY_BIN.exists():
        raise RuntimeError("Session mode uses Handy's speech model. Install Handy first.")
    r = subprocess.run([str(HANDY_BIN), "--transcribe-file", path, "--json"], capture_output=True, text=True,
                       timeout=timeout)
    for line in reversed(r.stdout.strip().splitlines()):
        try:
            return str(json.loads(line).get("text") or "").strip()
        except ValueError:
            continue
    raise RuntimeError("Handy couldn't transcribe: " + (r.stderr.strip().splitlines() or ["no output"])[-1][-200:])


_WHISPER_MODEL: Any = None


def whisper_transcribe(path: str, timeout: float = 30) -> str:
    """Windows fallback speech-to-text via faster-whisper (optional dependency). The model
    loads once and stays resident. timeout is unused here (transcription is in-process)."""
    global _WHISPER_MODEL
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise RuntimeError("Session mode on Windows needs a local speech model. Install one with "
                           "`pip install faster-whisper`, or set up Handy.") from e
    if _WHISPER_MODEL is None:
        size = os.environ.get("VA_WHISPER_MODEL", "base.en")
        _WHISPER_MODEL = WhisperModel(size, device="auto", compute_type="int8")
    segments, _info = _WHISPER_MODEL.transcribe(path, beam_size=1)
    return " ".join(seg.text for seg in segments).strip()


def default_transcribe(path: str, timeout: float = 30) -> str:
    """Pick the speech model for this machine: Handy when it is installed (the macOS default),
    otherwise the faster-whisper fallback on Windows."""
    if HANDY_BIN.exists():
        return handy_transcribe(path, timeout)
    if IS_WINDOWS:
        return whisper_transcribe(path, timeout)
    return handy_transcribe(path, timeout)


def is_noise(text: str) -> bool:
    words = re.sub(r"[^\w' ]+", " ", text.lower()).split()
    if not words:
        return True
    return " ".join(words) in FILLERS or all(w in FILLERS for w in words) and len(words) <= 2


class Session:
    def __init__(self, service: Any, spawn: Optional[Callable[[], Any]] = None,
                 transcribe: Callable[[str], str] = default_transcribe, clock: Callable[[], float] = time.time):
        self.service = service
        self.live = service.live
        self.spawn = spawn or self._spawn
        self.transcribe = transcribe
        self.clock = clock
        self.state = "off"
        self.speaking = False
        self.heard = ""
        self.error = ""
        self.turns: List[Dict[str, Any]] = []
        self.last_activity = 0.0
        self.proc: Any = None
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()  # guards state so a clip can't slip past a pause/stop
        self._clips = threading.Semaphore(1)  # one transcription at a time, in order

    # ------------------------------------------------------------ helper process

    def _spawn(self) -> Any:
        CLIP_DIR.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        return subprocess.Popen([str(listen_helper()), str(CLIP_DIR)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env)

    def ensure(self) -> bool:
        """Start the helper (hotkey watch, mic closed) if it isn't running."""
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return True
            try:
                self.proc = self.spawn()
            except Exception as e:
                self.error = str(e)
                return False
            threading.Thread(target=self._read, args=(self.proc,), name="session-listen", daemon=True).start()
            threading.Thread(target=self._idle_watch, name="session-idle", daemon=True).start()
            return True

    def _send(self, word: str) -> None:
        p = self.proc
        if p is None or p.poll() is not None:
            return
        try:
            p.stdin.write(word + "\n")
            p.stdin.flush()
        except (OSError, ValueError):
            pass

    def _read(self, proc: Any) -> None:
        for line in proc.stdout:
            try:
                self.on_event(json.loads(line))
            except ValueError:
                continue
        # Only the reader of the live helper may report it gone: a restart starts a new reader,
        # and this old one must not clobber the fresh session's state.
        if self.proc is proc and self.state != "off":
            self.state = "off"
            self.error = "The listener stopped. Start the session again."

    # ------------------------------------------------------------ controls

    def snapshot(self) -> Dict[str, Any]:
        return {"state": self.state, "speaking": self.speaking and self.state == "listening", "heard": self.heard,
                "error": self.error}

    def start(self) -> None:
        if not self.ensure():
            return
        self.state, self.error, self.heard, self.turns = "listening", "", "", []
        self.last_activity = self.clock()
        self._send("listen")

    def stop(self, why: str = "") -> None:
        with self._state_lock:
            was = self.state
            self.state, self.speaking, self.turns, self.heard = "off", False, [], ""
            if why:
                self.error = why
        self._send("mute")
        if was != "off":
            self._cancel_work()  # Stop means stop: drop whatever was already heard

    def pause(self) -> None:
        with self._state_lock:
            if self.state != "listening":
                return
            self.state, self.speaking = "paused", False
            self.last_activity = self.clock()
        self._send("mute")
        self._cancel_work()  # stop acting on anything already heard, keep the conversation for resume

    def _cancel_work(self) -> None:
        """Drop any command already heard: cancel the running one, empty the queue, close an open card."""
        try:
            self.service.stop_current()
        except Exception:
            pass

    def resume(self) -> None:
        if self.state == "paused":
            self.state = "listening"
            self.last_activity = self.clock()
            self._send("listen")
        elif self.state == "off":
            self.start()

    def toggle(self) -> None:
        if self.state == "off":
            self.start()
        else:
            self.stop()

    def control(self, action: str) -> None:
        fn = {"start": self.start, "stop": self.stop, "pause": self.pause, "resume": self.resume,
              "toggle": self.toggle}.get(action)
        if fn is None:
            raise ValueError("unknown action")
        fn()

    def _idle_watch(self) -> None:
        while self.proc is not None and self.proc.poll() is None:
            time.sleep(5)
            quiet = self.clock() - self.last_activity
            if self.state == "listening" and not self.service.busy and quiet > IDLE_END_S:
                self.stop("Session ended after 5 minutes of quiet.")
            elif self.state == "paused" and quiet > IDLE_END_S * 2:
                self.stop("Session ended after a long pause.")

    # ------------------------------------------------------------ events

    def on_event(self, d: Dict[str, Any]) -> None:
        if d.get("key") == "toggle":
            self.toggle()
        elif "speaking" in d:
            self.speaking = bool(d["speaking"])
            if self.speaking and self.state == "listening":
                self.last_activity = self.clock()
        elif d.get("clip"):
            threading.Thread(target=self.on_clip, args=(d["clip"], float(d.get("speech", -1))), daemon=True).start()
        elif d.get("error"):
            self.error = str(d["error"])
            if self.state != "off" and "microphone" in self.error:
                self.state = "off"

    def on_clip(self, path: str, speech: float) -> None:
        with self._clips:
            try:
                if self.state != "listening":
                    return
                if 0 <= speech < MIN_SPEECH:
                    return  # music, typing, a door: not speech
                try:
                    text = self.transcribe(path)
                except Exception as e:
                    self.error = str(e)
                    return
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            self.hear(text)

    def hear(self, text: str) -> Optional[str]:
        """What one utterance does. Returns what happened, for tests."""
        text = text.strip()
        if is_noise(text):
            return None
        with self._state_lock:
            if self.state != "listening":
                return None
            self.heard = text
            self.last_activity = self.clock()
        bare = text.strip(" .!?,").lower()
        if STOP_SESSION.match(bare):
            self.stop()
            return "stopped"
        if PAUSE_SESSION.match(bare):
            self.pause()
            return "paused"
        # Decide and act under the lock, so a pause or stop can't slip in between the two and
        # let a just-heard command answer a card or run after the user silenced the session.
        with self._state_lock:
            if self.state != "listening":
                return None
            prompt = self.live.prompt
            if prompt:  # a question is open: "yes, send it" / "no" / "the second one" answers it
                return self._answer(prompt, bare)
            job = self.service.submit(text, interrupt=False, context=self.context())
        if job is not None:
            threading.Thread(target=self._remember, args=(text, job), daemon=True).start()
            return "submitted"
        return "dropped"

    def say(self, text: str) -> Optional[str]:
        """A typed command: correct a mis-hear, or just type instead of talk. Deliberate, so it runs
        even when paused and without opening the mic, and it threads into the same conversation."""
        text = (text or "").strip()
        if not text:
            return None
        self.heard = text
        self.last_activity = self.clock()
        bare = text.strip(" .!?,").lower()
        prompt = self.live.prompt
        if prompt:  # a typed "yes"/"no"/name answers an open card too
            return self._answer(prompt, bare)
        job = self.service.submit(text, interrupt=False, context=self.context(), force=True)
        if job is not None:
            threading.Thread(target=self._remember, args=(text, job), daemon=True).start()
            return "submitted"
        return "dropped"

    def _answer(self, prompt: Dict[str, Any], bare: str) -> str:
        if prompt.get("kind") == "choose":
            opts = prompt.get("options") or []
            pick = choose_by_voice(bare, opts)
            if pick is not None:
                self.live.answer({"id": prompt.get("id"), "choice": pick})
                return "chose"
            if NO.match(bare):
                self.live.answer({"id": prompt.get("id"), "answer": "cancel"})
                return "cancelled"
            return "unclear"
        if YES.match(bare) and not NO.match(bare):
            self.live.answer({"id": prompt.get("id"), "answer": "confirm"})
            return "confirmed"
        if NO.match(bare):
            self.live.answer({"id": prompt.get("id"), "answer": "cancel"})
            return "cancelled"
        return "unclear"  # anything else waits: the card stays up for a click or a clear answer

    # ------------------------------------------------------------ follow-ups

    def _remember(self, text: str, job: Any) -> None:
        done = getattr(job, "done", None)
        if done is None:
            return
        done.wait(600)
        res = job.result
        if res is None:
            return
        self.turns.append({"at": self.clock(), "user": text, "you": res.message or ""})
        self.turns = self.turns[-MAX_TURNS:]

    def context(self) -> str:
        """Earlier turns of this session, so "make it bigger" or "the other Charles" make sense."""
        now = self.clock()
        recent = [t for t in self.turns if now - t["at"] < FOLLOW_UP_S]
        if not recent:
            return ""
        lines = [f"- The user said: {t['user']}\n  Result: {t['you'][:300]}" for t in recent]
        return "Earlier in this conversation (oldest first). Use it only to understand the new request:\n" + "\n".join(lines)


ORDINALS = {"first": 0, "one": 0, "1": 0, "second": 1, "two": 1, "2": 1, "third": 2, "three": 2, "3": 2,
            "fourth": 3, "four": 3, "4": 3, "last": -1}


def choose_by_voice(bare: str, options: List[str]) -> Optional[str]:
    """"the second one", "Charles Green", "the gmail one" -> an option, or None."""
    for o in options:
        if o.lower() in bare or bare in o.lower() and len(bare) > 3:
            return o
    for w in re.findall(r"[a-z0-9]+", bare):
        if w in ORDINALS:
            i = ORDINALS[w]
            if -len(options) <= i < len(options):
                return options[i]
    words = [w for w in re.findall(r"[a-z]+", bare) if len(w) > 2 and w not in ("the", "one", "please")]
    hits = [o for o in options if words and all(w in o.lower() for w in words)]
    return hits[0] if len(hits) == 1 else None
