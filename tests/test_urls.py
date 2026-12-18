"""The model never guesses a web address: one the user didn't say and no tool returned
becomes a top-result search for the name ("go to 2048" -> !ducky 2048)."""
from prototype.agent import Agent
from prototype.agent_types import ToolCall
from prototype.fakes import FakeHands
from prototype.llm import LlmReply, ScriptedBackend
from prototype.tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner

CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "max_steps": 6, "user_name": "Sam Lee", "dry_run": True}


def run(utterance, *calls):
    asker = FirstOptionAsker()
    llm = ScriptedBackend([LlmReply(calls=[c]) for c in calls] + [LlmReply(text="done")])
    return Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), llm).handle(utterance)


def test_guessed_address_becomes_top_result_search():
    res = run("i'd like to play a round of that 2048 thing", ToolCall("open_url", {"url": "https://2048.puzzle7.com"}))
    r = [x for x in res.results if x.tool in ("open_url", "web_search")]
    assert [(x.tool, x.args) for x in r] == [("web_search", {"query": "2048", "open_top": True})]


def test_second_guess_after_top_result_is_blocked():
    res = run("i'd like to play a round of that 2048 thing", ToolCall("web_search", {"query": "2048 game", "open_top": True}),
              ToolCall("open_url", {"url": "2048.com"}))
    assert res.results[-1].tool == "open_url" and not res.results[-1].ok
    assert sum(1 for x in res.results if x.tool == "web_search") == 1


def test_address_the_user_said_opens_as_is():
    res = run("i want facebook dot com up in safari please", ToolCall("open_url", {"url": "facebook.com", "browser": "Safari"}))
    assert [x.tool for x in res.results if x.ok] == ["open_url"]
