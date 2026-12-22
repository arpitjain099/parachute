"""Server, Handy hook and Handy settings, end to end without a microphone."""
import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prototype import handy
from prototype.agent import Agent
from prototype.config import HANDY_MARKER
from prototype.eval import args_match, score_line
from prototype.agent_types import ToolCall
from prototype.fakes import FakeHands
from prototype.llm import FakeBackend
from prototype.server import AgentService, extract_utterance, make_handler
from prototype.tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner

CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "max_steps": 6, "user_name": "",
       "server": {"host": "127.0.0.1", "port": 0}, "dry_run": True}


@pytest.fixture
def server():
    asker = FirstOptionAsker()
    agent = Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), FakeBackend())
    service = AgentService(CFG, agent, notify=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(service, port)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield port, service
    httpd.shutdown()


def post(port, path, body, headers=None, host=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if host:
        req.add_header("Host", host)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_handy_request_gets_marker_and_runs(server):
    port, service = server
    body = {"model": "voice-agent", "stream": False, "reasoning_effort": "none",
            "messages": [{"role": "user", "content": "Open Calculator."}]}
    started = time.time()
    code, data = post(port, "/v1/chat/completions", body)
    assert code == 200
    assert data["choices"][0]["message"]["content"] == HANDY_MARKER
    assert time.time() - started < 1.0  # answers before the work is done
    for _ in range(50):
        if service.jobs.empty() and not service.busy:
            break
        time.sleep(0.05)
    log = [json.loads(line) for line in service.log_path.read_text().splitlines()]
    assert log[-1]["tools"] == ["open_app"]
    assert "utterance" not in log[-1]  # transcripts are opt-in


def test_run_endpoint_waits_for_result(server):
    port, _ = server
    code, data = post(port, "/run", {"utterance": "volume twenty"})
    assert code == 200 and data["calls"] == [{"tool": "set_volume", "args": {"level": 20}}]


@pytest.mark.parametrize("headers,host,code", [
    ({"Origin": "https://evil.example"}, None, 403),
    ({}, "evil.example:80", 403),
])
def test_browser_requests_rejected(server, headers, host, code):
    port, _ = server
    got, _ = post(port, "/run", {"utterance": "volume 1"}, headers, host)
    assert got == code


def test_form_post_rejected(server):
    port, _ = server
    req = urllib.request.Request(f"http://127.0.0.1:{port}/run", data=b"utterance=volume", method="POST")
    req.add_header("Content-Type", "text/plain")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with pytest.raises(urllib.error.HTTPError) as e:
        opener.open(req, timeout=5)
    assert e.value.code == 415


def test_models_endpoint(server):
    port, _ = server
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/v1/models", timeout=5) as r:
        assert json.loads(r.read())["data"][0]["id"] == "voice-agent"


def test_extract_utterance_variants():
    assert extract_utterance({"messages": [{"role": "user", "content": "open safari"}]}) == "open safari"
    assert extract_utterance({"messages": [{"role": "user", "content": "<transcript>\nopen safari\n</transcript>\nClean it"}]}) == "open safari"
    assert extract_utterance({"messages": [{"role": "user", "content": "Clean this transcript:\n1. Fix\n\nTranscript:\nopen safari"}]}) == "open safari"
    assert extract_utterance({"messages": [{"role": "user", "content": [{"type": "text", "text": "mute"}]}]}) == "mute"


# ---------------------------------------------------------------- hook

def run_hook(hook: Path, text: str) -> str:
    out = subprocess.run([str(hook)], input=text.encode(), capture_output=True, timeout=5)
    assert out.returncode == 0
    return out.stdout.decode()


@pytest.fixture
def handy_dir(tmp_path, monkeypatch):
    d = tmp_path / "com.pais.handy"
    d.mkdir()
    monkeypatch.setattr(handy, "HANDY_DIR", d)
    monkeypatch.setattr(handy, "SETTINGS", d / "settings_store.json")
    monkeypatch.setattr(handy, "HOOK", d / "hooks" / "transcription")
    monkeypatch.setattr(handy, "USER_HOOK", d / "hooks" / "transcription.user")
    monkeypatch.setattr(handy, "running", lambda: False)
    return d


@pytest.mark.skipif(sys.platform == "win32", reason="Handy transcription hooks are a macOS shell feature")
def test_hook_swallows_commands_and_passes_dictation(handy_dir):
    handy.install_hook()
    assert handy.hook_status() == "ok"
    assert run_hook(handy.HOOK, HANDY_MARKER) == ""
    assert run_hook(handy.HOOK, HANDY_MARKER + " anything") == ""
    text = 'Dear team, the "plan" costs $5 & ships *now*.\n\n'
    assert run_hook(handy.HOOK, text) == text
    assert run_hook(handy.HOOK, "-n") == "-n"


@pytest.mark.skipif(sys.platform == "win32", reason="Handy transcription hooks are a macOS shell feature")
def test_hook_keeps_users_existing_hook(handy_dir):
    handy.HOOK.parent.mkdir()
    handy.HOOK.write_text("#!/bin/sh\ntr a-z A-Z\n")
    handy.HOOK.chmod(0o755)
    msg = handy.install_hook()
    assert "kept" in msg
    assert run_hook(handy.HOOK, "hello") == "HELLO"
    assert run_hook(handy.HOOK, HANDY_MARKER) == ""
    handy.remove_hook()
    assert run_hook(handy.HOOK, "hello") == "HELLO"


SAMPLE_SETTINGS = {"settings": {
    "bindings": {"transcribe": {"current_binding": "option+space"},
                 "transcribe_with_post_process": {"current_binding": "option+shift+space"}},
    "post_process_enabled": False, "post_process_provider_id": "openai",
    "post_process_providers": [{"id": "openai", "base_url": "https://api.openai.com/v1"},
                               {"id": "custom", "base_url": "http://localhost:11434/v1", "label": "Custom",
                                "api_format": "openai", "allow_base_url_edit": True, "models_endpoint": "/models",
                                "supports_structured_output": False}],
    "post_process_models": {"custom": ""}, "post_process_api_keys": {"openai": "sk-keep-me"},
    "post_process_prompts": [{"id": "default_improve_transcriptions", "name": "Improve", "prompt": "Clean: ${output}"}],
    "post_process_selected_prompt_id": None,
    "other_setting": 42,
}}


def test_configure_and_restore(handy_dir):
    handy.SETTINGS.write_text(json.dumps(SAMPLE_SETTINGS))
    ok, problems = handy.settings_status(8765)
    assert not ok and problems
    handy.configure(8765)
    ok, problems = handy.settings_status(8765)
    assert ok, problems
    s = json.loads(handy.SETTINGS.read_text())["settings"]
    assert s["other_setting"] == 42 and s["post_process_api_keys"]["openai"] == "sk-keep-me"
    assert any(p["prompt"] == "${output}" for p in s["post_process_prompts"])
    assert s["bindings"]["transcribe_with_post_process"]["current_binding"] == "option+shift+space"
    assert s["bindings"]["transcribe"]["current_binding"] == "option+space"  # dictation untouched
    # An install from before session mode bound Right Option in Handy; status flags it and
    # configure moves it back to Handy's default.
    raw = json.loads(handy.SETTINGS.read_text())
    raw["settings"]["bindings"]["transcribe_with_post_process"]["current_binding"] = "option_right"
    handy.SETTINGS.write_text(json.dumps(raw))
    ok, problems = handy.settings_status(8765)
    assert not ok and any("Right Option" in p for p in problems)
    handy.configure(8765)  # idempotent: one prompt, two backups
    s = json.loads(handy.SETTINGS.read_text())["settings"]
    assert sum(p["id"] == handy.PROMPT_ID for p in s["post_process_prompts"]) == 1
    handy.restore()
    assert json.loads(handy.SETTINGS.read_text()) == SAMPLE_SETTINGS


def test_configure_keeps_a_hotkey_the_user_chose(handy_dir):
    custom = json.loads(json.dumps(SAMPLE_SETTINGS))
    custom["settings"]["bindings"]["transcribe_with_post_process"]["current_binding"] = "ctrl+space"
    handy.SETTINGS.write_text(json.dumps(custom))
    handy.configure(8765)
    s = json.loads(handy.SETTINGS.read_text())["settings"]
    assert s["bindings"]["transcribe_with_post_process"]["current_binding"] == "ctrl+space"


def test_configure_refuses_while_handy_runs(handy_dir, monkeypatch):
    handy.SETTINGS.write_text(json.dumps(SAMPLE_SETTINGS))
    monkeypatch.setattr(handy, "running", lambda: True)
    with pytest.raises(RuntimeError):
        handy.configure(8765)


# ---------------------------------------------------------------- eval scoring

def test_scoring_rules():
    exp = {"expect": [{"tool": "gmail_compose", "args": {"to": "john@"}}]}
    assert score_line(exp, [ToolCall("lookup_contact", {"name": "john"}), ToolCall("gmail_compose", {"to": "john@example.com"})], False)[0]
    assert not score_line(exp, [ToolCall("gmail_compose", {"to": "sarah@example.com"})], False)[0]
    assert not score_line(exp, [ToolCall("gmail_compose", {"to": "john@x"}), ToolCall("trash_files", {"paths": ["a"]})], False)[0]
    assert score_line({"expect": [], "allow": ["web_search"]}, [ToolCall("web_search", {"query": "x"})], False)[0]
    assert not score_line({"expect": []}, [ToolCall("open_app", {"name": "x"})], False)[0]
    assert not score_line({"expect": [{"tool": "gmail_compose"}], "ask": True}, [ToolCall("gmail_compose", {"to": "a"})], False)[0]
    assert args_match({"paths": "dmg"}, {"paths": ["~/Downloads/Docker.dmg"]})
