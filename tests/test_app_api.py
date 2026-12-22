"""The Mac app's contract with the server: live state, prompts, activity, pause."""
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from prototype.agent import Agent
from prototype.agent_types import ToolCall
from prototype.fakes import FakeHands
from prototype.live import LiveState, WebAsker, WebConfirmer, confirm_prompt
from prototype.llm import LlmReply, ScriptedBackend
from prototype.server import AgentService, make_handler
from prototype.tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner

CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "max_steps": 6, "user_name": "",
       "server": {"host": "127.0.0.1", "port": 0}, "dry_run": True}


class Recorder:
    """Fallback confirmer/asker that records being used."""

    allows_real_hands = True

    def __init__(self):
        self.used = 0

    def confirm(self, call, summary):
        self.used += 1
        return None

    def choose(self, prompt, options):
        self.used += 1
        return None


def answer_when_asked(live, body_fn, delay=0.05):
    def run():
        for _ in range(200):
            snap = live.snapshot()
            if snap["prompt"]:
                time.sleep(delay)
                live.answer(body_fn(snap["prompt"]))
                return
            time.sleep(0.01)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


TRASH = ToolCall("trash_files", {"paths": ["~/Downloads/a.dmg", "~/Downloads/b.dmg"]})


def test_confirm_prompt_shape():
    p = confirm_prompt(TRASH, "Move 2 files to the Trash")
    assert p["title"] == "Move 2 files to Trash?"
    assert p["default"] == "cancel" and p["confirm_label"] == "Move to Trash"
    assert p["items"] == TRASH.args["paths"]
    assert p["fields"][0]["name"] == "paths" and p["fields"][0]["multiline"]
    assert confirm_prompt(ToolCall("quit_app", {"name": "Zoom"}), "")["default"] == "confirm"


def test_web_confirmer_uses_app_answer_with_edits():
    live, fb = LiveState(), Recorder()
    live.snapshot()  # an app window polled: the app is present
    c = WebConfirmer(live, fb, timeout_s=5)
    answer_when_asked(live, lambda p: {"id": p["id"], "answer": "confirm", "fields": {"paths": ["~/Downloads/a.dmg", " "]}})
    out = c.confirm(TRASH, "summary")
    assert out == {"paths": ["~/Downloads/a.dmg"]}
    assert fb.used == 0
    assert live.snapshot()["prompt"] is None


def test_web_confirmer_ignores_edits_to_fields_that_are_not_editable():
    live = LiveState()
    live.snapshot()
    c = WebConfirmer(live, Recorder(), timeout_s=5)
    answer_when_asked(live, lambda p: {"id": p["id"], "answer": "confirm", "fields": {"secret": "x", "paths": "~/x\n~/y"}})
    out = c.confirm(TRASH, "summary")
    assert out == {"paths": ["~/x", "~/y"]}


def test_web_confirmer_cancel_and_wrong_id():
    live = LiveState()
    live.snapshot()
    c = WebConfirmer(live, Recorder(), timeout_s=5)
    assert live.answer({"id": "p_nope", "answer": "confirm"}) is False
    answer_when_asked(live, lambda p: {"id": p["id"], "answer": "cancel"})
    assert c.confirm(TRASH, "summary") is None


def test_web_confirmer_times_out_as_cancel():
    live = LiveState()
    live.snapshot()
    c = WebConfirmer(live, Recorder(), timeout_s=0.3)
    t0 = time.time()
    assert c.confirm(TRASH, "summary") is None
    assert time.time() - t0 < 3


def test_falls_back_to_dialog_without_app():
    live, fb = LiveState(), Recorder()
    assert WebConfirmer(live, fb, timeout_s=5).confirm(TRASH, "s") is None
    assert WebAsker(live, fb, timeout_s=5).choose("Which Alex?", ["Alex Kim", "Alex Rivera"]) is None
    assert fb.used == 2


def test_web_asker_choice_must_be_an_option():
    live = LiveState()
    live.snapshot()
    a = WebAsker(live, Recorder(), timeout_s=5)
    answer_when_asked(live, lambda p: {"id": p["id"], "choice": "Alex Rivera"})
    assert a.choose("Which Alex?", ["Alex Kim", "Alex Rivera"]) == "Alex Rivera"
    answer_when_asked(live, lambda p: {"id": p["id"], "choice": "Mallory"})
    assert a.choose("Which Alex?", ["Alex Kim", "Alex Rivera"]) is None


def test_result_phase_falls_back_to_idle(monkeypatch):
    import prototype.live as live_mod

    monkeypatch.setattr(live_mod, "hold_for", lambda message: 0.05)
    live = LiveState()
    live.started("open calculator")
    assert live.snapshot()["phase"] == "working"
    from prototype.agent_types import AgentRunResult

    live.finished(AgentRunResult(utterance="open calculator", source="fast_intent", message="Opened Calculator."), False)
    assert live.snapshot()["phase"] == "done"
    time.sleep(0.1)
    assert live.snapshot()["phase"] == "idle"


# ---------------------------------------------------------------- over HTTP

@pytest.fixture
def server():
    asker = FirstOptionAsker()
    # The model's one scripted reply: trash two installers (used by the activity test).
    llm = ScriptedBackend([LlmReply(calls=[ToolCall("trash_files", {"paths": ["~/Downloads/Zoom.pkg", "~/Downloads/Slack-4.41.dmg"]})])])
    agent = Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), llm)
    service = AgentService(dict(CFG), agent, notify=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(service, port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port, service
    httpd.shutdown()


def call(port, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method="GET" if body is None else "POST")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if r.headers.get_content_type() == "application/json" else raw)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_activity_and_ui_after_commands(server):
    port, _ = server
    assert call(port, "/run", {"utterance": "open calculator"})[0] == 200
    assert call(port, "/run", {"utterance": "trash the dmg files in downloads"})[0] == 200
    code, act = call(port, "/api/activity")
    assert code == 200 and len(act["items"]) == 2
    newest, older = act["items"]
    assert newest["kind"] == "files" and newest["undo"] is True
    assert older["kind"] == "app" and older["undo"] is False
    ui = call(port, "/api/ui")[1]
    assert ui["phase"] == "done" and ui["cloud"] == "" and ui["prompt"] is None
    code, out = call(port, "/api/undo", {})
    assert code == 200 and out["ok"]
    assert all(not i["undo"] for i in call(port, "/api/activity")[1]["items"])


def test_remember_activity_carries_memory_id(server):
    port, _ = server
    call(port, "/run", {"utterance": "remember that my phone is 415 555 0100"})
    item = call(port, "/api/activity")[1]["items"][0]
    assert item["kind"] == "memory" and item["memory_id"]


def test_pause_ignores_handy_commands(server):
    port, service = server
    assert call(port, "/api/pause", {"paused": True})[1]["paused"] is True
    assert call(port, "/v1/chat/completions", {"messages": [{"role": "user", "content": "open safari"}]})[0] == 200
    time.sleep(0.3)
    assert call(port, "/api/activity")[1]["items"] == []
    assert call(port, "/api/pause", {"paused": "yes"})[0] == 400


def test_config_validation(server, monkeypatch):
    port, service = server
    import prototype.config as config_mod

    saved = []
    monkeypatch.setattr(config_mod, "save", lambda cfg: saved.append(dict(cfg)))
    assert call(port, "/api/config", {"confirm_timeout_s": 5000})[0] == 400
    assert call(port, "/api/config", {"log_transcripts": "true"})[0] == 400
    assert call(port, "/api/config", {"user_name": "x"})[0] == 400
    assert call(port, "/api/config", {"log_transcripts": True})[0] == 200
    assert service.cfg["log_transcripts"] is True and saved


def test_onboarding_open_rejects_unknown_target(server):
    port, _ = server
    assert call(port, "/api/onboarding/open", {"target": "file:///etc/passwd"})[0] == 400


@pytest.mark.parametrize("path", ["/app/../server.py", "/app/x.py", "/app/.hidden.html", "/app/a/b.html",
                                  "/app/%2e%2e%2fserver.py"])
def test_static_pages_cannot_escape(server, path):
    port, _ = server
    assert call(port, path)[0] == 404


def test_other_origins_cannot_answer_prompts(server):
    port, _ = server
    code, _ = call(port, "/api/ui/answer", {"id": "x", "answer": "confirm"}, headers={"Origin": "https://evil.example"})
    assert code == 403


def test_onboarding_shows_handy_connected_once_it_is(server, monkeypatch):
    # Regression: the check compared hook_status() with "installed", a value it never returns,
    # so a connected Handy still showed a "Connect Handy" button.
    from prototype import handy
    port, _ = server
    monkeypatch.setattr(handy, "installed", lambda: True)
    monkeypatch.setattr(handy, "running", lambda: True)
    monkeypatch.setattr(handy, "version", lambda: "0.10.3")
    monkeypatch.setattr(handy, "settings_status", lambda p: (True, []))
    monkeypatch.setattr(handy, "hook_status", lambda: "ok")
    status, body = call(port, "/api/onboarding")
    assert status == 200 and body["handy"]["connected"] is True
    monkeypatch.setattr(handy, "hook_status", lambda: "missing")
    assert call(port, "/api/onboarding")[1]["handy"]["connected"] is False


def test_each_allow_button_asks_for_one_permission_only(server, monkeypatch):
    # Regression: every "Allow" button used to fire every macOS prompt at once.
    from prototype import doctor
    port, _ = server
    asked = []
    fake = {n: (lambda n=n: asked.append(n)) for n in ("Contacts", "Reminders", "Calendar", "Finder", "Downloads")}
    monkeypatch.setattr(doctor, "PERMISSIONS", fake)
    status, body = call(port, "/api/onboarding/permission", {"name": "Contacts"})
    assert status == 200 and body == {"name": "Contacts", "ok": True, "detail": ""}
    assert asked == ["Contacts"]
    call(port, "/api/onboarding/permission", {"name": "Downloads"})
    assert asked == ["Contacts", "Downloads"]
    assert call(port, "/api/onboarding/permission", {"name": "Everything"})[0] == 400
    assert call(port, "/api/onboarding/permissions", {})[0] == 404  # the old ask-for-all endpoint is gone


def test_permission_status_never_prompts(server, monkeypatch):
    from prototype import doctor
    port, _ = server
    monkeypatch.setattr(doctor, "PERMISSIONS", {"Contacts": lambda: (_ for _ in ()).throw(AssertionError("prompted"))})
    monkeypatch.setattr(doctor, "permission_status", lambda: {"Contacts": "allowed", "Calendar": "undecided"})
    status, body = call(port, "/api/onboarding/permission-status", {})
    assert status == 200 and body["status"]["Contacts"] == "allowed"


def test_long_results_stay_up_longer():
    from prototype.live import hold_for
    assert hold_for("Done.") == 4.0
    assert 10 < hold_for(" ".join(["word"] * 36)) <= 15
    assert hold_for(" ".join(["word"] * 400)) == 15


def test_newest_command_wins_and_stop_stops():
    gate = threading.Event()

    class SlowBackend(ScriptedBackend):
        def chat(self, *a, **k):
            gate.wait(5)
            return super().chat(*a, **k)

    asker = FirstOptionAsker()
    llm = SlowBackend([LlmReply(calls=[ToolCall("trash_files", {"paths": ["~/Downloads/Zoom.pkg"]})])] * 3)
    agent = Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), llm)
    service = AgentService(dict(CFG), agent, notify=False)
    first = service.submit("please frobnicate the widget thing", wait=True)
    for _ in range(100):
        if service.busy:
            break
        time.sleep(0.02)
    queued = service.submit("please frobnicate the other widget", wait=True)
    assert service.submit("stop") is None  # "stop" only stops
    gate.set()
    assert first.done.wait(5) and queued.done.wait(5)
    assert first.result.stopped and "trash_files" not in [c.tool for c in first.result.calls]
    assert queued.result.stopped and queued.result.message.startswith("Skipped")


# --------------------------------------------------------------- OpenRouter key flow (GUI)

def test_openrouter_validate_rejects_a_non_openrouter_key(server):
    # Pure format check: a key that is not sk-or- is rejected with no network call.
    port, _ = server
    code, out = call(port, "/api/brain/openrouter/validate", {"key": "sk-123-some-other-provider"})
    assert code == 200
    assert out["ok"] is False and "openrouter" in out["error"].lower()


def test_openrouter_use_switches_reasoning_to_cloud_then_back(server, monkeypatch):
    import prototype.config as config_mod
    import prototype.llm as llm_mod

    # Stub the live key check and the Keychain write, and keep config.save off the real file.
    monkeypatch.setattr(llm_mod, "validate_openrouter_key", lambda key, timeout=10: {"ok": True, "label": "test-key"})
    saved = {}
    monkeypatch.setattr(config_mod, "keychain_set", lambda account, secret: bool(saved.__setitem__(account, secret)) or True)
    monkeypatch.setattr(config_mod, "save", lambda cfg, path=None: path)

    port, service = server
    code, out = call(port, "/api/brain/openrouter/use",
                     {"key": "sk-or-v1-abcdef", "model": "anthropic/claude-3.5-sonnet"})
    assert code == 200 and out["ok"] is True
    assert out["model"] == "anthropic/claude-3.5-sonnet" and out["cloud"] == "openrouter.ai"
    assert service.cfg["llm"]["base_url"].startswith("https://openrouter.ai")
    assert service.cfg["llm"]["api_key_account"] == "openrouter"
    assert saved.get("openrouter") == "sk-or-v1-abcdef"

    # Switch back to local: cloud badge clears and the endpoint returns to loopback.
    code, out = call(port, "/api/brain/local", {})
    assert code == 200 and out["ok"] is True
    assert out["cloud"] in (None, "")
    assert service.cfg["llm"]["base_url"].startswith("http://127.0.0.1")
    assert service.cfg["llm"]["api_key_account"] == ""


def test_openrouter_use_refuses_a_bad_key_and_does_not_switch(server, monkeypatch):
    import prototype.config as config_mod
    import prototype.llm as llm_mod

    monkeypatch.setattr(llm_mod, "validate_openrouter_key",
                        lambda key, timeout=10: {"ok": False, "error": "OpenRouter rejected that key."})
    # keychain_set must never be reached when validation fails.
    monkeypatch.setattr(config_mod, "keychain_set",
                        lambda account, secret: (_ for _ in ()).throw(AssertionError("key saved despite bad validation")))
    monkeypatch.setattr(config_mod, "save", lambda cfg, path=None: path)

    port, service = server
    before = service.cfg["llm"]["base_url"]
    code, out = call(port, "/api/brain/openrouter/use", {"key": "sk-or-v1-bad", "model": "x/y"})
    assert code == 400 and "rejected" in out["error"].lower()
    assert service.cfg["llm"]["base_url"] == before  # unchanged


# --------------------------------------------------------------- multi-provider key flow (GUI)

def test_provider_list_exposes_the_presets(server):
    # The GUI loads the picker from this endpoint; it must carry the OpenAI-compatible set.
    port, _ = server
    code, out = call(port, "/api/brain/providers")
    assert code == 200
    ids = [p["id"] for p in out["providers"]]
    assert ids == ["openrouter", "openai", "gemini", "anthropic", "deepseek", "custom"]
    openai = next(p for p in out["providers"] if p["id"] == "openai")
    assert openai["base_url"] == "https://api.openai.com/v1" and openai["default_model"]


def test_provider_validate_rejects_an_unknown_provider(server):
    port, _ = server
    code, out = call(port, "/api/brain/provider/validate", {"provider": "nope", "key": "x"})
    assert code == 400 and out["ok"] is False


def test_provider_use_switches_to_openai_with_its_base_url(server, monkeypatch):
    import prototype.config as config_mod
    import prototype.llm as llm_mod

    seen = {}
    monkeypatch.setattr(llm_mod, "validate_provider_key",
                        lambda base, key, model="", timeout=10: seen.__setitem__("base", base) or {"ok": True})
    saved = {}
    monkeypatch.setattr(config_mod, "keychain_set", lambda account, secret: bool(saved.__setitem__(account, secret)) or True)
    monkeypatch.setattr(config_mod, "save", lambda cfg, path=None: path)

    port, service = server
    code, out = call(port, "/api/brain/provider/use",
                     {"provider": "openai", "key": "sk-test", "model": "gpt-4o-mini"})
    assert code == 200 and out["ok"] is True and out["model"] == "gpt-4o-mini"
    assert service.cfg["llm"]["base_url"] == "https://api.openai.com/v1"
    assert service.cfg["llm"]["api_key_account"] == "openai"
    assert saved.get("openai") == "sk-test"
    assert seen["base"] == "https://api.openai.com/v1"


def test_provider_use_accepts_a_custom_base_url(server, monkeypatch):
    import prototype.config as config_mod
    import prototype.llm as llm_mod

    monkeypatch.setattr(llm_mod, "validate_provider_key", lambda base, key, model="", timeout=10: {"ok": True})
    monkeypatch.setattr(config_mod, "keychain_set", lambda account, secret: True)
    monkeypatch.setattr(config_mod, "save", lambda cfg, path=None: path)

    port, service = server
    code, out = call(port, "/api/brain/provider/use",
                     {"provider": "custom", "key": "k", "model": "local-llm",
                      "base_url": "https://my-host.example/v1"})
    assert code == 200 and out["ok"] is True
    assert service.cfg["llm"]["base_url"] == "https://my-host.example/v1"
    assert service.cfg["llm"]["api_key_account"] == "custom"


def test_provider_use_custom_requires_a_base_url(server, monkeypatch):
    import prototype.config as config_mod
    import prototype.llm as llm_mod

    monkeypatch.setattr(config_mod, "keychain_set",
                        lambda account, secret: (_ for _ in ()).throw(AssertionError("saved without base URL")))
    monkeypatch.setattr(config_mod, "save", lambda cfg, path=None: path)

    port, service = server
    before = service.cfg["llm"]["base_url"]
    code, out = call(port, "/api/brain/provider/use", {"provider": "custom", "key": "k", "model": "m"})
    assert code == 400 and "base url" in out["error"].lower()
    assert service.cfg["llm"]["base_url"] == before


def test_version_endpoint_reports_the_running_build(server, monkeypatch):
    import prototype.server as server_mod

    # Pretend GitHub published a newer release so update_available flips on without a network call.
    monkeypatch.setattr(server_mod, "_update_cache", {})
    monkeypatch.setattr(server_mod, "check_update",
                        lambda timeout=4.0: {"version": server_mod.APP_VERSION, "latest": "9.9.9",
                                             "update_available": True, "checked": True,
                                             "url": "https://github.com/arpitjain099/parachute/releases/tag/v9.9.9"})
    port, _ = server
    code, out = call(port, "/api/version")
    assert code == 200
    assert out["version"] == server_mod.APP_VERSION
    assert out["update_available"] is True
    assert out["latest"] == "9.9.9"


def test_update_check_endpoint_bypasses_the_cache(server, monkeypatch):
    import prototype.server as server_mod

    seen = {}

    def fake_check(timeout=4.0, force=False):
        seen["force"] = force
        return {"version": "0.1.0", "latest": "0.2.0", "update_available": True,
                "checked": True, "url": "u"}

    monkeypatch.setattr(server_mod, "check_update", fake_check)
    port, _ = server
    code, out = call(port, "/api/update/check", {})
    assert code == 200
    assert seen["force"] is True
    assert out["update_available"] is True


def test_doctor_detects_a_reachable_ollama_even_when_not_on_path(monkeypatch):
    from prototype import doctor
    cfg = {"server": {"port": 8765},
           "llm": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:4b-instruct"}}
    # Endpoint answers with the wanted model; PATH has no ollama (the menu-bar app case).
    monkeypatch.setattr(doctor, "ollama_models", lambda base: ["qwen3:4b-instruct"])
    monkeypatch.setattr(doctor, "_ollama_installed", lambda: False)
    monkeypatch.setattr(doctor.config_mod, "llm_destination", lambda cfg: None)
    rows = {name: (status, detail) for status, name, detail, _fix in doctor.run_checks(cfg)}
    assert "Ollama" not in rows  # no false "not installed"
    assert rows["Local model"][0] == doctor.OK
    assert "installed" in rows["Local model"][1]


def test_doctor_separates_not_installed_from_not_running(monkeypatch):
    from prototype import doctor
    cfg = {"server": {"port": 8765},
           "llm": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:4b-instruct"}}
    monkeypatch.setattr(doctor, "ollama_models",
                        lambda base: (_ for _ in ()).throw(OSError("refused")))
    monkeypatch.setattr(doctor.config_mod, "llm_destination", lambda cfg: None)

    monkeypatch.setattr(doctor, "_ollama_installed", lambda: True)
    rows = {name: detail for _s, name, detail, _f in doctor.run_checks(cfg)}
    assert rows["Ollama"] == "installed but not running"

    monkeypatch.setattr(doctor, "_ollama_installed", lambda: False)
    rows = {name: detail for _s, name, detail, _f in doctor.run_checks(cfg)}
    assert rows["Ollama"] == "not installed"


def test_check_update_treats_404_as_up_to_date_not_offline(monkeypatch):
    import prototype.server as server_mod
    import urllib.request, urllib.error

    server_mod._update_cache.clear()

    def raise_404(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", raise_404)
    out = server_mod.check_update(force=True)
    assert out["checked"] is True          # reached GitHub, so not "offline"
    assert out["update_available"] is False
    assert out["latest"] == ""
    server_mod._update_cache.clear()


def test_check_update_reports_offline_on_a_network_error(monkeypatch):
    import prototype.server as server_mod
    import urllib.request, urllib.error

    server_mod._update_cache.clear()

    def raise_net(req, timeout=0):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(urllib.request, "urlopen", raise_net)
    out = server_mod.check_update(force=True)
    assert out["checked"] is False
    server_mod._update_cache.clear()
