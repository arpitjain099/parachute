"""App control through accessibility: the safety rules and the agent loop around it."""

import sys

import pytest

from prototype import ui_control
from prototype.agent import Agent
from prototype.agent_types import ToolCall
from prototype.fakes import FAKE_WINDOW, FakeHands
from prototype.llm import LlmReply, ScriptedBackend
from prototype.tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner

STATE = {"chat": FAKE_WINDOW}
CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "user_name": ""}


def test_reading_is_free_and_plain_clicks_run():
    assert ui_control.risk("get_app_state", {"app": "Chat"}, STATE) == "read"
    assert ui_control.risk("click", {"app": "Chat", "element_index": "1"}, STATE) == "low"  # New Message
    assert ui_control.risk("type_text", {"app": "Chat", "text": "hi"}, STATE) == "low"
    assert ui_control.risk("press_key", {"app": "Chat", "key": "cmd+f"}, STATE) == "low"


def test_irreversible_actions_ask_first():
    assert ui_control.risk("click", {"app": "Chat", "element_index": "6"}, STATE) == "high"  # Send
    assert ui_control.risk("click", {"app": "Chat", "element_index": "7"}, STATE) == "high"  # Delete Conversation
    assert ui_control.risk("press_key", {"app": "Chat", "key": "Return"}, STATE) == "high"
    assert ui_control.risk("press_key", {"app": "Chat", "key": "cmd+q"}, STATE) == "high"
    assert ui_control.risk("click", {"app": "Chat", "element_index": "99"}, STATE) == "high"  # never seen
    assert ui_control.risk("click", {"app": "Other", "element_index": "1"}, STATE) == "high"  # never read that app


def test_web_buttons_confirm_because_the_page_controls_their_labels():
    # A page sets its own accessibility names, so a benign label is no proof of safety.
    # In a browser every page button confirms first; links and typing stay quiet.
    web = {"google chrome": "0 standard window Shop\n1 button Cancel\n2 link Home\n"
                            "3 text field Email\n4 button Search"}
    assert ui_control.risk("click", {"app": "Google Chrome", "element_index": "1"}, web) == "high"  # "Cancel" could submit
    assert ui_control.risk("click", {"app": "Google Chrome", "element_index": "4"}, web) == "high"  # Search button too
    assert ui_control.risk("click", {"app": "Google Chrome", "element_index": "2"}, web) == "low"   # link: navigation
    assert ui_control.risk("type_text", {"app": "Google Chrome", "element_index": "3", "text": "a@b.co"}, web) == "low"
    # Native apps are untouched: the OS provides their labels, so a benign one stays trusted.
    assert ui_control.risk("click", {"app": "Chat", "element_index": "1"}, STATE) == "low"  # New Message


def test_show_me_mode_describes_actions_without_doing_them():
    # "Show me": the real screen is read, but actions are described, not performed.
    asker = FirstOptionAsker()
    runner = ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True, show_only=True)
    r_read = runner.execute(ToolCall("get_app_state", {"app": "Chat"}))
    assert r_read.executed and not r_read.shown  # reading still runs, so the preview is grounded
    r_act = runner.execute(ToolCall("open_app", {"name": "Calculator"}))
    assert r_act.shown and not r_act.executed and r_act.ok and r_act.output  # described, not done
    # The same action runs for real when show_only is off.
    plain = ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True)
    done = plain.execute(ToolCall("open_app", {"name": "Calculator"}))
    assert done.executed and not done.shown


def test_confirmation_names_the_element():
    assert ui_control.describe("click", {"app": "Chat", "element_index": "6"}, STATE) == "Click \u201cbutton Send\u201d in Chat"


def test_long_windows_are_cut_at_a_line():
    body = "\n".join(f"{i} row item {i}" for i in range(3000))
    out = ui_control._trim_state(f"preamble\n<app_state>\n{body}\n</app_state>\nfooter")
    assert len(out) <= ui_control.MAX_STATE_CHARS + 60 and out.endswith("scroll to see it)") and "preamble" not in out


def run(replies):
    asker = FirstOptionAsker()
    confirmer = AutoApproveConfirmer()
    hands = FakeHands(asker)
    agent = Agent(CFG, ToolRunner(hands, confirmer, asker, dry_run=True), ScriptedBackend(replies))
    res = agent.handle("open my chat with sarah and say I'm running late")
    return res, confirmer, hands


def test_agent_reads_the_window_then_acts_and_send_asks_first():
    res, confirmer, hands = run([
        LlmReply(calls=[ToolCall("get_app_state", {"app": "Chat"})]),
        LlmReply(calls=[ToolCall("click", {"app": "Chat", "element_index": "3"})]),
        LlmReply(calls=[ToolCall("type_text", {"app": "Chat", "element_index": "5", "text": "I'm running late"})]),
        LlmReply(calls=[ToolCall("get_app_state", {"app": "Chat"})]),  # reading again is not a loop
        LlmReply(calls=[ToolCall("click", {"app": "Chat", "element_index": "6"})]),
        LlmReply(calls=[ToolCall("reply", {"text": "Sent."})]),  # answering blind: the agent looks first
        LlmReply(calls=[ToolCall("reply", {"text": "Sent."})]),
    ])
    tools = [c.tool for c in res.calls]
    assert tools == ["get_app_state", "click", "type_text", "get_app_state", "click", "get_app_state", "reply"]
    assert [c.args.get("element_index") for c in confirmer.seen] == ["6"]  # only Send asked
    assert res.message == "Sent."


def test_elements_by_name():
    r = ui_control.resolve
    assert r({"app": "Chat", "element": "Send"}, STATE)["element_index"] == "6"
    assert r({"app": "Chat", "element": "sarah chen"}, STATE)["element_index"] == "3"
    assert ui_control.risk("click", {"app": "Chat", "element": "Send"}, STATE) == "high"
    assert ui_control.risk("click", {"app": "Chat", "element": "New Message"}, STATE) == "low"
    import pytest
    from prototype.tools import ToolError
    with pytest.raises(ToolError):
        r({"app": "Chat", "element": "Archive"}, STATE)


def test_a_send_into_the_wrong_conversation_is_refused():
    # The exact failure seen live: the click on Mia didn't open her chat, a group stayed open.
    screen = """0 standard window WhatsApp
	11 button message, hello, 02:03, Sent to Team Chat, Delivered
	24 button Team Chat: Members: Alex Rivera
	27 container Description: Messages in chat with Team Chat
	40 text area (settable) Description: Compose message"""
    import pytest
    from prototype.tools import ToolError
    with pytest.raises(ToolError, match="not Mia"):
        ui_control.check_recipient("press_key", {"app": "WhatsApp", "key": "Return", "to": "Mia"}, screen)
    assert ui_control.check_recipient("press_key", {"to": "team chat"}, screen) == "Team Chat"
    # The chat list mentions people too; only the open conversation counts.
    assert ui_control.open_conversation(screen) == ["Team Chat"]


def test_agent_never_sends_to_the_wrong_person():
    res, confirmer, hands = run([
        LlmReply(calls=[ToolCall("get_app_state", {"app": "Chat"})]),
        LlmReply(calls=[ToolCall("type_text", {"app": "Chat", "text": "hello"})]),
        LlmReply(calls=[ToolCall("press_key", {"app": "Chat", "key": "Return", "to": "John Appleseed"})]),
        LlmReply(calls=[ToolCall("reply", {"text": "Sent to John."})]),
    ])
    assert confirmer.seen == []  # refused before any confirmation: Sarah Chen's chat is open
    blocked = [r for r in res.results if r.tool == "press_key"][0]
    assert not blocked.ok and "not John Appleseed" in str(blocked.output)
    assert res.message.startswith("Didn't do it: The open conversation is Sarah Chen")


def _exe(path):
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_mac_cua_from_a_checkout_or_a_binary(tmp_path, monkeypatch):
    monkeypatch.delenv("VA_MAC_CUA", raising=False)
    (tmp_path / "cua" / ".venv" / "bin").mkdir(parents=True)
    _exe(tmp_path / "cua" / ".venv" / "bin" / "python")
    (tmp_path / "cua" / "main.py").write_text("")
    assert ui_control.find_mac_cua({"ui": {"mac_cua": str(tmp_path / "cua")}}) == [
        str(tmp_path / "cua" / ".venv" / "bin" / "python"), str(tmp_path / "cua" / "main.py")]
    binary = _exe(tmp_path / "va-mac-cua")
    monkeypatch.setenv("VA_MAC_CUA", str(binary))
    assert ui_control.find_mac_cua({}) == [str(binary)]
    assert ui_control.find_mac_cua({"ui": {"mac_cua": str(tmp_path / "nothing")}}) == [str(binary)]


@pytest.mark.skipif(sys.platform == "win32", reason="macOS va-mac-cua discovery; Windows uses va-uia.exe (see test_windows_branch_resolves_va_uia)")
def test_the_app_finds_mac_cua_next_to_the_frozen_server(tmp_path, monkeypatch):
    monkeypatch.delenv("VA_MAC_CUA", raising=False)
    server = _exe(tmp_path / "voice-agent-server")
    monkeypatch.setattr(ui_control.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ui_control.sys, "executable", str(server))
    monkeypatch.setattr(ui_control, "REPO", tmp_path / "no-repo")
    assert ui_control.find_mac_cua({}) is None
    binary = _exe(tmp_path / "va-mac-cua")
    assert ui_control.find_mac_cua({}) == [str(binary.resolve())]


def test_mac_cua_runs_text_only_and_as_its_own_program(monkeypatch):
    monkeypatch.setenv("_PYI_PARENT_PROCESS_LEVEL", "1")
    env = ui_control._child_env()
    assert env["MAC_CUA_SCREENSHOTS"] == "0" and env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
