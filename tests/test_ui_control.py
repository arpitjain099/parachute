"""App control through accessibility: the safety rules and the agent loop around it."""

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
        LlmReply(calls=[ToolCall("reply", {"text": "Sent."})]),  # answering blind: sent back to look
        LlmReply(calls=[ToolCall("get_app_state", {"app": "Chat"})]),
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
