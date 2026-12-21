"""Session mode: start once, then talk. The listener and Handy are faked; the server is real."""
import threading
import time

from prototype.agent_types import AgentRunResult
from prototype.live import LiveState
from prototype.session import Session, choose_by_voice, is_noise


class FakeProc:
    def __init__(self):
        self.sent = []
        self.stdin = self
        self.stdout = iter(())

    def poll(self):
        return None

    def write(self, s):
        self.sent.append(s.strip())

    def flush(self):
        pass


class FakeService:
    def __init__(self):
        self.live = LiveState()
        self.busy = False
        self.submitted = []
        self.cancelled = 0
        self.last_force = False

    def submit(self, text, interrupt=True, context="", force=False):
        self.submitted.append((text, interrupt, context))
        self.last_force = force
        job = type("J", (), {})()
        job.done = threading.Event()
        job.result = AgentRunResult(utterance=text, source="llm", message=f"did {text}")
        job.done.set()
        return job

    def stop_current(self):
        self.cancelled += 1


def make(clock=None):
    svc = FakeService()
    proc = FakeProc()
    s = Session(svc, spawn=lambda: proc, transcribe=lambda p: "open the calculator",
                clock=clock or time.time)
    return s, svc, proc


def test_tap_starts_and_ends_a_session_and_opens_the_mic_only_while_listening():
    s, _, proc = make()
    s.on_event({"key": "toggle"})
    assert s.state == "listening" and proc.sent[-1] == "listen"
    s.on_event({"key": "toggle"})
    assert s.state == "off" and proc.sent[-1] == "mute"


def test_pause_keeps_the_conversation_and_closes_the_mic():
    s, svc, proc = make()
    s.start()
    s.hear("open the calculator")
    time.sleep(0.05)
    s.pause()
    assert s.state == "paused" and proc.sent[-1] == "mute" and s.turns
    assert s.hear("open safari") is None  # paused: nothing is heard
    s.resume()
    assert s.state == "listening" and proc.sent[-1] == "listen"


def test_speech_waits_its_turn_and_carries_earlier_turns():
    s, svc, _ = make()
    s.start()
    assert s.hear("write an email to charles") == "submitted"
    time.sleep(0.05)
    s.hear("make the subject hello")
    text, interrupt, context = svc.submitted[-1]
    assert interrupt is False  # an aside never kills the running command
    assert "write an email to charles" in context and "did write an email to charles" in context


def test_noise_and_fillers_are_dropped():
    s, svc, _ = make()
    s.start()
    for t in ["", "um", "uh huh", "Okay.", "  ", "hmm"]:
        assert s.hear(t) is None
    assert not svc.submitted
    assert is_noise("um okay") and not is_noise("open notes")


def test_non_speech_clips_never_reach_handy(tmp_path):
    s, svc, _ = make()
    s.start()
    seen = []
    s.transcribe = lambda p: seen.append(p) or "open notes"
    clip = tmp_path / "c.wav"
    clip.write_bytes(b"x")
    s.on_clip(str(clip), 0.12)  # the classifier said: not speech
    assert not seen and not clip.exists()
    clip.write_bytes(b"x")
    s.on_clip(str(clip), 0.9)
    assert seen and svc.submitted[-1][0] == "open notes" and not clip.exists()


def test_voice_answers_an_open_card():
    s, svc, _ = make()
    s.start()
    answers = []
    s.live.prompt = {"id": "p1", "kind": "confirm"}
    s.live.answer = lambda body: answers.append(body) or True
    assert s.hear("Yes, go ahead and send it.") == "confirmed"
    assert s.hear("No, wait.") == "cancelled"
    assert s.hear("and also make it bold") == "unclear"  # not an answer: nothing happens
    assert [a["answer"] for a in answers] == ["confirm", "cancel"]
    assert not svc.submitted


def test_voice_picks_from_a_which_question():
    opts = ["Charles Green <hello@charles.green>", "Charles Wu <cwu@work.example>"]
    assert choose_by_voice("the second one", opts) == opts[1]
    assert choose_by_voice("charles wu", opts) == opts[1]
    assert choose_by_voice("the green one", opts) == opts[0]
    assert choose_by_voice("whatever", opts) is None


def test_spoken_session_controls():
    s, _, proc = make()
    s.start()
    assert s.hear("Pause.") == "paused" and s.state == "paused"
    s.resume()
    assert s.hear("That's all.") == "stopped" and s.state == "off" and proc.sent[-1] == "mute"


def test_quiet_session_ends_itself():
    now = [1000.0]
    s, _, _ = make(clock=lambda: now[0])
    s.start()
    now[0] += 301
    # the watcher's check, run once by hand
    if s.state == "listening" and not s.service.busy and s.clock() - s.last_activity > 300:
        s.stop("Session ended after 5 minutes of quiet.")
    assert s.state == "off" and "5 minutes" in s.error


def test_server_session_speech_does_not_interrupt_but_stop_does():
    from prototype.server import AgentService

    class SlowAgent:
        def __init__(self):
            self.stop = threading.Event()
            self.seen = []

        def handle(self, utterance, context=""):
            self.seen.append((utterance, context))
            for _ in range(40):
                if self.stop.is_set():
                    return AgentRunResult(utterance=utterance, source="llm", stopped=True, message="Stopped.")
                time.sleep(0.01)
            return AgentRunResult(utterance=utterance, source="llm", message="done")

    agent = SlowAgent()
    svc = AgentService({"llm": {"model": "m", "base_url": "http://127.0.0.1:1/v1", "keep_alive": "0"}}, agent, notify=False)
    a = svc.submit("first", interrupt=False)
    time.sleep(0.05)
    b = svc.submit("second thing", interrupt=False, context="ctx")
    a.done.wait(3)
    b.done.wait(3)
    assert a.result.message == "done" and b.result.message == "done"
    assert agent.seen[1] == ("second thing", "ctx")
    c = svc.submit("third", interrupt=False)
    time.sleep(0.05)
    assert svc.submit("stop", interrupt=False) is None
    c.done.wait(3)
    assert c.result.stopped


def test_real_listener_splits_a_recording_at_the_pause(tmp_path):
    """The native listener, fed a recording (no mic): two utterances, two clips, both speech."""
    import json
    import shutil
    import subprocess

    import pytest

    if not (shutil.which("swiftc") and shutil.which("say")):
        pytest.skip("needs macOS with the Xcode command line tools")
    from prototype.session import listen_helper

    audio = tmp_path / "two.aiff"
    subprocess.run(["say", "-o", str(audio), "open the calculator please [[slnc 1500]] what time is it"], check=True)
    out = subprocess.run([str(listen_helper()), str(tmp_path / "clips"), "--file", str(audio)],
                         capture_output=True, text=True, timeout=120).stdout
    clips = [json.loads(line) for line in out.splitlines() if '"clip"' in line]
    assert len(clips) == 2
    assert all(c["speech"] > 0.5 and 0.8 < c["secs"] < 3 for c in clips)


def test_server_exits_when_app_is_gone(tmp_path):
    # A stand-in for the app: a process that ends. The watcher must take the server down with it.
    import subprocess, sys, textwrap
    from pathlib import Path
    app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"])
    threading.Thread(target=app.wait, daemon=True).start()  # reap it, as launchd would
    code = textwrap.dedent(f"""
        import time
        from prototype.__main__ import exit_with_app
        exit_with_app("{app.pid}", every=0.1)
        time.sleep(10)
        raise SystemExit(3)
    """)
    t0 = time.time()
    r = subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parent.parent), timeout=20)
    app.wait()
    assert r.returncode == 0 and time.time() - t0 < 5


def test_stop_cancels_the_running_command_not_just_the_mic():
    s, svc, proc = make()
    s.start()
    assert s.hear("delete all my files") == "submitted"
    before = svc.cancelled
    s.stop()
    assert s.state == "off" and proc.sent[-1] == "mute"
    assert svc.cancelled == before + 1  # Stop also cancels whatever was already running/queued


def test_pause_cancels_the_running_command_and_keeps_the_conversation():
    s, svc, proc = make()
    s.start()
    s.hear("open the calculator")
    time.sleep(0.05)
    before = svc.cancelled
    s.pause()
    assert s.state == "paused" and proc.sent[-1] == "mute"
    assert svc.cancelled == before + 1 and s.turns  # cancels in-flight work, keeps turns for resume


def test_typed_command_runs_even_while_paused_without_opening_the_mic():
    s, svc, proc = make()
    s.start()
    s.pause()
    sent_before = list(proc.sent)
    assert s.say("open notes") == "submitted"
    assert svc.submitted[-1][0] == "open notes" and svc.last_force is True  # bypasses the paused gate
    assert proc.sent == sent_before and s.state == "paused"  # no "listen": mic stays closed


def test_typed_command_works_with_no_active_session():
    s, svc, _ = make()
    assert s.state == "off"
    assert s.say("what time is it") == "submitted"
    assert svc.submitted[-1][0] == "what time is it" and svc.last_force is True


def test_typed_answer_resolves_an_open_card():
    s, svc, _ = make()
    s.start()
    svc.live.prompt = {"id": "p1", "kind": "confirm", "title": "Send it?", "expires_at": time.time() + 60}
    assert s.say("yes") == "confirmed"


def test_a_dead_old_reader_does_not_clobber_a_freshly_started_session():
    s, svc, proc = make()
    s.proc = proc
    s.state = "listening"
    other = FakeProc()  # a different, older helper process whose reader loop just ended
    s._read(other)
    assert s.state == "listening"  # only the live proc's reader may mark the session stopped
