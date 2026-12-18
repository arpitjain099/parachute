from datetime import datetime

import pytest

from prototype import fast_intents
from prototype.agent import Agent
from prototype.agent_types import ToolCall
from prototype.apps import AppIndex
from prototype.fakes import FAKE_APPS, FakeHands
from prototype.llm import FakeBackend, LlmReply, ScriptedBackend, parse_text_calls, strip_think
from prototype.skills import gmail
from prototype.text import normalize, words_to_number
from prototype.tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner
from prototype.tools_mac import parse_due

APPS = AppIndex(FAKE_APPS)
NOW = datetime(2026, 12, 17, 10, 0)
CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "max_steps": 6, "user_name": "Test User"}


def fast(text):
    r = fast_intents.match(normalize(text), APPS, NOW)
    return None if r is None else [(c.tool, c.args) for c in r.calls]


@pytest.mark.parametrize("text,expected", [
    ("Open Safari.", [("open_app", {"name": "Safari"})]),
    ("notes", [("open_app", {"name": "Notes"})]),  # command mode: a bare app name opens it
    ("um can you open slack please", [("open_app", {"name": "Slack"})]),
    ("open safary", [("open_app", {"name": "Safari"})]),
    ("open vs code", [("open_app", {"name": "Visual Studio Code"})]),
    ("volume thirty", [("set_volume", {"level": 30})]),
    ("set the volume to 150%", [("set_volume", {"level": 100})]),
    ("mute", [("set_volume", {"change": "mute"})]),
    ("next song", [("media_control", {"action": "next"})]),
    ("go to github dot com", [("open_url", {"url": "github.com"})]),
    ("open my downloads folder", [("open_file", {"path": "~/Downloads"})]),
    ("open spotify and play", [("open_app", {"name": "Spotify"}), ("media_control", {"action": "play"})]),
    ("undo that", [("undo_last", {})]),
    ("what's sarah's email", [("lookup_contact", {"name": "sarah"})]),
    ("find alexander titov on telegram", [("lookup_contact", {"name": "alexander titov"}), ("open_app", {"name": "Telegram"})]),
    ("list files in downloads older than thirty days", [("list_folder", {"path": "~/Downloads", "older_than_days": 30})]),
    ("google the weather in paris and open calendar", [("web_search", {"query": "the weather in paris"}), ("open_app", {"name": "Calendar"})]),
])
def test_fast_intents(text, expected):
    assert fast(text) == expected


@pytest.mark.parametrize("text", [
    "the meeting moved to friday",
    "i need to open the window later",
    "open the pod bay doors",       # not an installed app: left to the model
    "close the deal by friday",
    "safary notes",                  # a bare name opens only on an exact match, never a fuzzy guess
])
def test_no_fast_match(text):
    assert fast(text) is None


def test_cancel():
    r = fast_intents.match("never mind", APPS, NOW)
    assert r.cancel


def test_reminder_times():
    calls = fast("remind me to send the report at three pm")
    assert calls[0][1] == {"title": "Send the report", "due": "2026-12-17T15:00"}
    calls = fast("remind me to take out the trash tonight at eight")
    assert calls[0][1]["due"] == "2026-12-17T20:00"
    calls = fast("remind me in 20 minutes to stretch")
    assert calls[0][1] == {"title": "Stretch", "due": "2026-12-17T10:20"}
    r = fast_intents.match(normalize("remind me to drink water every 2 hours"), APPS, NOW)
    assert r.calls[0].args == {"title": "Drink water"} and "Repeating" in r.note


def test_parse_due_rolls_past_times_forward():
    assert parse_due("9am", NOW) == datetime(2026, 12, 18, 9, 0)
    assert parse_due("tomorrow", NOW) == datetime(2026, 12, 18, 9, 0)
    assert parse_due("2026-12-20T14:30", NOW) == datetime(2026, 12, 20, 14, 30)
    assert parse_due("gibberish words", NOW) is None


def test_words_to_number():
    assert words_to_number("thirty five") == 35
    assert words_to_number("a hundred") == 100
    assert words_to_number("seventy-two percent") == 72
    assert words_to_number("loud") is None


@pytest.mark.parametrize("text,expected", [
    ("email john about moving friday's meeting", ("compose", "john", "moving friday's meeting", "", "about")),
    ("reply to sarah's email about the budget", ("reply", "sarah", "the budget", "", "")),
    ("search my email for the flight confirmation", ("search", "", "", "the flight confirmation", "")),
    ("did sarah email me about the budget", ("search", "", "", "from:sarah the budget", "")),
    ("email sarah the budget numbers", ("compose", "sarah", "the budget numbers", "", "")),
])
def test_gmail_parse(text, expected):
    assert gmail.parse(normalize(text)) == expected


def agent_with(llm):
    asker = FirstOptionAsker()
    return Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), llm, now=lambda: NOW)


def test_gmail_compose_flow_without_llm():
    agent = agent_with(FakeBackend())
    res = agent.handle("email John about moving Friday's meeting")
    tools = [c.tool for c in res.action_calls]
    assert tools == ["lookup_contact", "gmail_compose"]
    compose = res.action_calls[-1].args
    assert compose["to"] == "john@example.com"
    assert "Hi John" in compose["body"] and "Test" in compose["body"]


def test_gmail_ambiguous_contact_asks():
    agent = agent_with(FakeBackend())
    res = agent.handle("email alex about the launch")
    assert res.asked_user
    assert res.action_calls[-1].args["to"] == "alex@example.com"


def test_agent_loop_multi_step_and_reply():
    llm = ScriptedBackend([
        LlmReply(calls=[ToolCall("list_folder", {"path": "~/Downloads"})]),
        LlmReply(calls=[ToolCall("trash_files", {"paths": ["~/Downloads/Docker.dmg"]})]),
        LlmReply(calls=[ToolCall("reply", {"text": "Trashed 1 installer."})]),
    ])
    res = agent_with(llm).handle("clean up the installers")
    assert [c.tool for c in res.action_calls] == ["list_folder", "trash_files"]
    assert res.message == "Trashed 1 installer."
    assert res.results[1].confirmed


def test_agent_loop_stops_on_repeat_and_caps_steps():
    llm = ScriptedBackend([LlmReply(calls=[ToolCall("list_reminders", {})]) for _ in range(10)])
    res = agent_with(llm).handle("what should i be doing")
    assert [c.tool for c in res.action_calls] == ["list_reminders"]
    assert res.llm_calls == 2


def test_agent_loop_repairs_bad_args_once():
    llm = ScriptedBackend([
        LlmReply(calls=[ToolCall("set_volume", {"level": "loud"})]),
        LlmReply(calls=[ToolCall("set_volume", {"level": 80})]),
        LlmReply(calls=[ToolCall("no_action", {})]),
    ])
    res = agent_with(llm).handle("make it pretty loud in here")
    assert [c.args for c in res.action_calls] == [{"level": 80}]
    assert res.parse_failures == 1


def test_bare_text_no_action():
    res = agent_with(ScriptedBackend([LlmReply(text="no_action")])).handle("lunch was great today")
    assert res.action_calls == []
    assert res.message.startswith("No command recognized")


def test_parse_text_calls_shapes():
    assert parse_text_calls('{"tool": "open_app", "args": {"name": "Safari"}}') == [ToolCall("open_app", {"name": "Safari"})]
    assert parse_text_calls('<tool_call>{"name": "set_volume", "arguments": {"level": 5}}</tool_call>') == [ToolCall("set_volume", {"level": 5})]
    assert parse_text_calls('Sure! [{"tool":"mute"}]') == [ToolCall("mute", {})]
    assert parse_text_calls("no json here") == []
    assert strip_think("<think>hmm</think> hello") == "hello"


# Real speech: polite wrappers, self-corrections, hesitations, speech-to-text splits.
def routed(text):
    from prototype.text import command_form

    cmd = command_form(normalize(text))
    if cmd is None:
        return None
    r = fast_intents.match(cmd, APPS, NOW)
    return None if r is None else [(c.tool, c.args) for c in r.calls]


@pytest.mark.parametrize("text,tool", [
    ("would you mind turning the volume down a bit", "set_volume"),
    ("sorry to bother you but can you open notes", "open_app"),
    ("uh open, no wait, quit spotify", "quit_app"),
    ("open figma, um, sorry, open notion", "open_app"),
    ("open you tube", "open_url"),
    ("turn the volume too fifty", "set_volume"),
    ("do you know my address", "recall"),
    ("stop remembering my address", "forget"),
])
def test_messy_speech_routes(text, tool):
    out = routed(text)
    assert out and out[-1][0] == tool, out


def test_correction_keeps_only_the_corrected_command():
    assert routed("uh open, no wait, quit spotify") == [("quit_app", {"name": "Spotify"})]


def test_unclear_correction_is_left_to_the_model():
    assert routed("set a reminder for, um, thursday, actually friday at 3 to call the bank") is None


@pytest.mark.parametrize("text", [
    "tell him to open the file before the meeting",
    "can you send me the deck when it's ready",
    "we should search for a better vendor",
    "I need to remind myself to stop procrastinating",
])
def test_dictation_still_does_nothing(text):
    assert routed(text) is None


def test_spoken_email_is_joined():
    from prototype.text import command_form

    assert "alex.kim@work.com" in command_form(normalize("don't forget that alex kim's email is alex dot kim at work dot com"))


# A rule fires only when it understands the whole sentence. Each of these used to run part of
# the request and drop the rest (a second step, a message body, a time, a target app, a second
# file); now the rules step aside and the model reads it all.
@pytest.mark.parametrize("text", [
    pytest.param("message sarah saying hello on telegram", id="messaging-body-in-name"),
    pytest.param("find my tax pdfs and move them to documents", id="file-search-tail"),
    pytest.param("google best pizza near me and text it to sarah", id="web-search-tail"),
    pytest.param("search for flights to tokyo in safari", id="web-search-in-browser"),
    pytest.param("what's the weather in tokyo and text it to sarah", id="weather-place-tail"),
    pytest.param("who is the ceo of apple and text the answer to sarah", id="general-question-tail"),
    pytest.param("get the phone number for sarah and call her", id="contact-name-tail"),
    pytest.param("remind me to buy milk tomorrow and add eggs to my shopping list", id="reminder-second-step"),
    pytest.param("remind me to call mom at 5pm on whatsapp", id="reminder-unread-time"),
    pytest.param("block off friday from 2 to 4 for deep work and turn on do not disturb", id="event-title-tail"),
    pytest.param("remember john prefers morning meetings and schedule one for monday", id="event-title-pronoun"),
    pytest.param("am i free tomorrow at 3 and if so add lunch with john", id="free-busy-tail"),
    pytest.param("remember that sarah's birthday is march third and add it to my calendar", id="memory-value-tail"),
    pytest.param("close the safari window", id="close-window-not-quit"),
    pytest.param("look up how to make pancakes and add the ingredients to my reminders", id="write-needs-lookup"),
    pytest.param("schedule a meeting with sarah tomorrow at 3 in google calendar", id="split-inside-phrase"),
    pytest.param("quit slack and zoom", id="bare-app-borrows-verb"),
    pytest.param("open safari and actually search for flights to tokyo", id="and-actually-not-correction"),
    pytest.param("email sarah about the budget and add a meeting to my calendar", id="gmail-second-step"),
    pytest.param("write to alex on slack saying the build is broken", id="gmail-other-app"),
    pytest.param("email my resume and the cover letter to john", id="gmail-two-files"),
    pytest.param("find the email from united and forward it to sarah", id="gmail-forward-not-file"),
    pytest.param("move the pdfs in downloads to documents and then open finder", id="files-cleanup-dest-tail"),
    pytest.param("move my resume and the cover letter to documents", id="files-two-named-files"),
])
def test_partial_matches_go_to_the_model(text):
    res = agent_with(FakeBackend()).handle(text)
    assert res.source == "llm" and res.action_calls == [], (res.source, res.action_calls)


@pytest.mark.parametrize("text,tools", [
    ("text yuki on telegram", ["lookup_contact", "open_app"]),
    ("search for restaurants in paris", ["web_search"]),
    ("remind me to call mom at 5pm", ["create_reminder"]),
    ("remind me to call mom and dad", ["create_reminder"]),
    ("am i free tomorrow at 3 pm", ["list_events"]),
    ("close safari", ["quit_app"]),
    ("open slack and zoom", ["open_app", "open_app"]),
    ("check my calendar tomorrow and then remind me to prep at eight am", ["list_events", "create_reminder"]),
    ("find my resume pdf and email it to john", ["search_files", "lookup_contact", "gmail_compose"]),
    ("send my resume to john and tell him i'm interested", ["search_files", "lookup_contact", "gmail_compose"]),
    ("delete my old resume", ["search_files", "trash_files"]),
])
def test_whole_commands_still_run_without_the_model(text, tools):
    res = agent_with(FakeBackend()).handle(text)
    assert res.source != "llm" and [c.tool for c in res.action_calls] == tools, (res.source, res.action_calls)
