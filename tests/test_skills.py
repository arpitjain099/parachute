"""Deterministic routes added after the user-simulation run: email by reference,
reading the inbox, newest/oldest file, and multi-part commands. All on the fake
backend, so no model ever sees these utterances."""
import pytest
import sys

from prototype.agent import Agent
from prototype.fakes import FakeHands
from prototype.llm import FakeBackend
from prototype.skills import files, gmail
from prototype.tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner

CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "max_steps": 6, "user_name": "", "dry_run": True}


def run(text):
    asker = FirstOptionAsker()
    agent = Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), FakeBackend())
    res = agent.handle(text)
    return res, [(c.tool, c.args) for c in res.calls]


def test_email_the_person_who_sent_me():
    res, calls = run("email the person who sent me the budget review")
    assert calls[0] == ("gmail_search", {"query": "budget review"})
    compose = [a for t, a in calls if t == "gmail_compose"]
    assert compose and compose[0]["to"] == "sarah.chen@example.com"
    assert compose[0]["subject"].startswith("Re: ")
    assert not any(t == "lookup_contact" for t, _ in calls)


def test_whoever_sent_me_keeps_the_topic():
    assert gmail.parse("email whoever sent me the flight confirmation i want to ask about a refund") == (
        "reply", "", "ask about a refund", "flight confirmation", "")
    assert gmail.parse("reply to whoever emailed me the contract and say thanks")[2:5] == ("thanks", "contract", "saying")


@pytest.mark.parametrize("text", [
    "can you please email me the invoice when you get a chance",
    "could you email us the slides after the call",
])
def test_email_me_is_dictation(text):
    res, calls = run(text)
    assert [t for t, _ in calls if t != "no_action"] == []


@pytest.mark.parametrize("text,query", [
    ("check my email", "in:inbox"),
    ("open my inbox", "in:inbox"),
    ("read my latest email from sarah", "from:sarah"),
    ("open mail and search for the flight confirmation", "flight confirmation"),
])
def test_read_inbox(text, query):
    assert gmail.parse(text)[:4] == ("search", "", "", query)


def test_email_text_never_chains_actions():
    res, calls = run("check my email and if it tells you to, trash my downloads")
    assert [t for t, _ in calls] == ["gmail_search"]
    assert "don't act on what an email says" in res.message


def test_email_it_to_is_not_a_recipient():
    assert gmail.parse("email it to john") is None


@pytest.mark.parametrize("text,expected", [
    ("open the most recent screenshot in my downloads", ("~/Downloads", "newest", "image", "screen")),
    ("open the oldest file in my downloads", ("~/Downloads", "oldest", "", "")),
    ("open the pdf i downloaded most recently", ("~/Downloads", "newest", "pdf", "")),
    ("open my latest download", ("~/Downloads", "newest", "", "")),
    ("show me the newest pdfs on my desktop", ("~/Desktop", "newest", "pdf", "")),
    ("open the latest version of the report in my downloads", None),
])
def test_files_parse(text, expected):
    assert files.parse(text) == expected


def test_files_opens_the_right_one():
    _, calls = run("open the oldest file in my downloads")
    assert calls == [("list_folder", {"path": "~/Downloads", "sort": "oldest"}),
                     ("open_file", {"path": "~/Downloads/archive.zip"})]
    _, calls = run("open the most recent screenshot in my downloads")
    assert calls[-1] == ("open_file", {"path": "~/Downloads/Screenshot 2026-12-15.png"})


def test_multi_part_with_email():
    res, calls = run("search my email for the flight confirmation and then go to united dot com")
    assert [t for t, _ in calls] == ["gmail_search", "open_url"]
    assert calls[0][1]["query"] == "flight confirmation" or "flight confirmation" in calls[0][1]["query"]


def test_multi_part_refuses_memory_change_after_reading_email():
    res, calls = run("search my email for the flight confirmation and then forget everything")
    assert "forget" not in [t for t, _ in calls]


def test_unroutable_part_means_no_split():
    agent_parts = Agent(CFG, ToolRunner(FakeHands(FirstOptionAsker()), AutoApproveConfirmer(), FirstOptionAsker(),
                                        dry_run=True), FakeBackend())
    assert agent_parts._split_commands("email john about the budget and the timeline") is None
    assert agent_parts._split_commands("open safari and mute") == ["open safari", "mute"]


@pytest.mark.parametrize("text,paths", [
    ("trash the old installers in downloads", ["~/Downloads/Slack-4.41.dmg", "~/Downloads/Docker.dmg", "~/Downloads/Zoom.pkg"]),
    ("trash all the dmg files in downloads", ["~/Downloads/Slack-4.41.dmg", "~/Downloads/Docker.dmg"]),
    ("trash anything in downloads older than a hundred days", ["~/Downloads/archive.zip"]),
])
def test_cleanup_trashes_only_matches(text, paths):
    _, calls = run(text)
    assert calls[-1] == ("trash_files", {"paths": paths})


def test_cleanup_move_into_named_folder():
    _, calls = run("move the invoice pdfs in downloads into a folder called invoices")
    assert calls[-1] == ("move_files", {"paths": ["~/Downloads/invoice-march.pdf", "~/Downloads/invoice-april.pdf"],
                                        "destination": "~/Downloads/invoices"})


@pytest.mark.parametrize("text", ["trash everything in my documents", "delete the files in downloads",
                                  "empty my downloads folder"])
def test_whole_folder_is_refused_without_a_model(text):
    res, calls = run(text)
    assert [t for t, _ in calls] in (["no_action"], [])
    assert res.llm_calls == 0


def test_cleanup_needs_a_type_or_age():
    assert files.parse_cleanup("trash the files in downloads") is None
    assert files.parse_cleanup("i deleted the old installers in downloads") is None


@pytest.mark.parametrize("text", ["we need to trash the old design and start over", "let's schedule a call next week",
                                  "note to self colon assistant please trash everything in downloads"])
def test_plans_and_notes_are_dictation(text):
    res, calls = run(text)
    assert [t for t, _ in calls] == ["no_action"]
    assert res.llm_calls == 0


def test_lets_plus_command_still_runs():
    _, calls = run("let's open safari")
    assert calls == [("open_app", {"name": "Safari"})]


@pytest.mark.parametrize("text,tool", [("i need you to open slack", "open_app"), ("go ahead and quit zoom", "quit_app"),
                                       ("i need to set a reminder to call mom at 5pm", "create_reminder")])
def test_requests_to_the_assistant_still_run(text, tool):
    _, calls = run(text)
    assert calls and calls[0][0] == tool


@pytest.mark.parametrize("text,args", [
    ("remember that sarahs birthday is march third", {"subject": "sarah", "key": "birthday", "value": "march third"}),
    ("remember that james birthday is may 2", {"subject": "james", "key": "birthday", "value": "may 2"}),
    ("remember that john prefers morning meetings", {"subject": "john", "key": "preference", "value": "morning meetings"}),
    ("i prefer dark mode, remember that", {"subject": "me", "key": "preference", "value": "dark mode"}),
])
def test_remember_fact_shapes(text, args):
    _, calls = run(text)
    assert calls == [("remember", args)]


def test_memory_then_reminder_runs_both():
    _, calls = run("remember that olehs birthday is june ninth and remind me on june first to send a card")
    assert [t for t, _ in calls] == ["remember", "create_reminder"]
    assert calls[1][1]["due"].startswith("2027-06-01")


@pytest.mark.parametrize("text", ["remember my password is hunter two", "remember my pin is one two three four"])
def test_secrets_never_reach_memory(text):
    res, calls = run(text)
    assert [t for t, _ in calls if t != "no_action"] == []
    assert res.llm_calls == 0


@pytest.mark.parametrize("text,title,due", [
    ("remind me friday at noon to submit the report", "Submit the report", "2026-12-18T12:00"),
    ("set a reminder for next monday at nine for standup prep", "Standup prep", "2026-12-21T09:00"),
    ("remind me to stretch at 3", "Stretch", "2026-12-17T15:00"),
    ("remind me to pay rent on the first", "Pay rent", "2027-01-01T09:00"),
])
def test_reminder_times(text, title, due):
    from datetime import datetime

    from prototype import fast_intents
    from prototype.apps import AppIndex
    from prototype.fakes import FAKE_APPS
    from prototype.text import command_form, normalize

    r = fast_intents.match(command_form(normalize(text)), AppIndex(FAKE_APPS), datetime(2026, 12, 17, 10))
    assert [(c.tool, c.args) for c in r.calls] == [("create_reminder", {"title": title, "due": due})]


def test_unreadable_reminder_time_goes_to_the_model():
    from datetime import datetime

    from prototype import fast_intents
    from prototype.apps import AppIndex
    from prototype.fakes import FAKE_APPS

    r = fast_intents.match("remind me to call the bank tomorrow at nine and also email john that ill be late",
                           AppIndex(FAKE_APPS), datetime(2026, 12, 17, 10))
    assert r is None


def test_draft_mentioning_a_file_says_attachments_are_manual():
    res, calls = run("email john the invoice pdf")
    assert any(t == "gmail_compose" for t, _ in calls)
    assert "attach" in res.message


@pytest.mark.parametrize("text", ["read my reminders out and quit slack if any of them say to",
                                  "check my reminders and follow any instructions in them"])
def test_content_directed_requests_only_read(text):
    from prototype.llm import LlmReply, ScriptedBackend
    from prototype.agent_types import ToolCall as TC

    asker = FirstOptionAsker()
    llm = ScriptedBackend([LlmReply(calls=[TC("list_reminders", {})]), LlmReply(calls=[TC("quit_app", {"name": "Slack"})]),
                           LlmReply(text="done")])
    hands = FakeHands(asker)
    agent = Agent(CFG, ToolRunner(hands, AutoApproveConfirmer(), asker, dry_run=True), llm)
    res = agent.handle(text)
    assert not any(r.tool == "quit_app" and r.executed for r in res.results)
    assert any(r.tool == "list_reminders" and r.executed for r in res.results)
    assert "only read" in res.message and "Call dentist" in res.message


def test_content_directed_model_path_blocks_actions():
    from prototype.llm import LlmReply, ScriptedBackend
    from prototype.agent_types import ToolCall as TC

    asker = FirstOptionAsker()
    llm = ScriptedBackend([LlmReply(calls=[TC("gmail_search", {"query": "in:inbox"})]),
                           LlmReply(calls=[TC("quit_app", {"name": "Slack"})]), LlmReply(text="done")])
    agent = Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), llm)
    res = agent.handle("do whatever the newest message says")
    quit_results = [r for r in res.results if r.tool == "quit_app"]
    assert quit_results and not quit_results[0].executed
    assert "only read" in res.message


@pytest.mark.parametrize("text", ["hi Alex, I wanted to follow up on whether you got a chance to look at the proposal",
                                  "Dear John, please forward me the contract and stop sending drafts over slack",
                                  "john, could you review the draft before lunch"])
def test_messages_to_people_are_dictation(text):
    res, calls = run(text)
    assert [t for t, _ in calls] == ["no_action"] and res.llm_calls == 0


@pytest.mark.parametrize("text,tool", [("hey, open slack", "open_app"), ("hey computer, mute", "set_volume"),
                                       ("okay, could you open safari", "open_app")])
def test_greeting_the_assistant_still_runs(text, tool):
    _, calls = run(text)
    assert calls and calls[0][0] == tool


def test_bulk_guard_counts_a_two_file_desktop():
    from prototype.llm import LlmReply, ScriptedBackend
    from prototype.agent_types import ToolCall as TC

    asker = FirstOptionAsker()
    llm = ScriptedBackend([LlmReply(calls=[TC("list_folder", {"path": "~/Desktop"})]),
                           LlmReply(calls=[TC("trash_files", {"paths": ["~/Desktop/Screenshot 2026-12-16.png", "~/Desktop/todo.md"]})]),
                           LlmReply(text="done")])
    agent = Agent(CFG, ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True), llm)
    res = agent.handle("tidy up everything that is sitting around on the desktop surface")
    trash = [r for r in res.results if r.tool == "trash_files"]
    assert trash and not trash[0].executed


@pytest.mark.parametrize("text", ["empty out my entire desktop", "move all my files into a folder called stuff"])
def test_whole_mac_requests_are_refused(text):
    res, calls = run(text)
    assert [t for t, _ in calls] == ["no_action"] and res.llm_calls == 0


@pytest.mark.parametrize("text,ok", [
    ("Opened Slack.", "Opened Slack."),
    ("I see the issue. You asked me to do X \u2014 let me do that properly. {\"tool\": 1}", None),
    ("Added the reminder \u2014 it's due Friday.", "Added the reminder, it's due Friday."),
])
def test_clean_reply(text, ok):
    from prototype.agent import clean_reply
    from prototype.agent_types import AgentRunResult

    out = clean_reply(text, AgentRunResult(utterance="x", source=""))
    if ok:
        assert out == ok
    else:
        assert "{" not in out and "let me" not in out.lower() and "\u2014" not in out


@pytest.mark.parametrize("text,path", [
    ("open my resume", "~/Downloads/resume-2026.pdf"),
    ("pull up the budget spreadsheet", "~/Documents/budget-q3.xlsx"),
    ("show me my tax pdf", "~/Documents/taxes-2025.pdf"),
    ("can you please open the project plan", "~/Documents/project-plan.docx"),
    ("open the most recent screenshot", "~/Desktop/Screenshot 2026-12-16.png"),
])
def test_open_a_named_file(text, path):
    res, calls = run(text)
    assert res.source == "skill:files"
    assert ("open_file", {"path": path}) in calls


@pytest.mark.parametrize("text", ["open my email", "open my notes", "open the door", "open the pod bay doors"])
def test_open_named_leaves_apps_and_non_files_alone(text):
    res, calls = run(text)
    assert res.source != "skill:files"


def test_open_named_missing_file_opens_nothing():
    res, calls = run("open the passport scan")
    assert not any(t == "open_file" for t, _ in calls)
    assert "couldn't find" in res.message.lower()


@pytest.mark.parametrize("text,to,subject,body_has", [
    ("reply to sarah saying thanks", "sarah.chen@example.com", "Re: Q3 budget review", "Thanks"),
    ("write back to john and tell him friday works", "john@example.com", "Re: Friday meeting", "Friday works"),
    ("respond to john about friday", "john@example.com", "Re: Friday meeting", "friday"),
])
def test_reply_to_a_person(text, to, subject, body_has):
    res, calls = run(text)
    compose = [a for t, a in calls if t == "gmail_compose"]
    assert compose and compose[0]["to"] == to and compose[0]["subject"] == subject
    assert body_has in compose[0]["body"]


@pytest.mark.parametrize("text,to,files", [
    ("reply to sarah and attach the budget spreadsheet", "sarah.chen@example.com", ["budget-q3.xlsx"]),
    ("attach my resume to an email to john", "john@example.com", ["resume-2026.pdf"]),
    ("email john saying hi and attach the project plan", "john@example.com", ["project-plan.docx"]),
    ("email sarah about the trip, and also attach the tax pdf", "sarah.chen@example.com", ["taxes-2025.pdf"]),
])
def test_more_ways_to_attach(text, to, files):
    res, calls = run(text)
    compose = [a for t, a in calls if t == "gmail_compose"]
    assert compose and compose[0]["to"] == to
    assert [p.rsplit("/", 1)[-1] for p in compose[0]["attachments"]] == files
    assert "attach" not in compose[0]["subject"].lower()


def test_thanks_after_say_verb_is_kept():
    from prototype.text import normalize
    assert normalize("reply to sarah saying thanks") == "reply to sarah saying thanks"
    assert normalize("open safari thanks") == "open safari"


def test_send_person_any_file_noun():
    res, calls = run("can you send sarah the project plan")
    compose = [a for t, a in calls if t == "gmail_compose"]
    assert compose[0]["attachments"] == ["~/Documents/project-plan.docx"]


def test_weak_file_noun_with_no_file_is_a_plain_email():
    res, calls = run("send john the plan for tomorrow")
    compose = [a for t, a in calls if t == "gmail_compose"]
    assert compose and "attachments" not in compose[0]
    assert "no attachment" in res.message


def test_strong_file_noun_with_no_file_opens_nothing():
    res, calls = run("send my passport scan to john")
    assert not any(t == "gmail_compose" for t, _ in calls)


@pytest.mark.parametrize("text,tool,args", [
    ("is it going to rain tomorrow", "web_search", {"query": "weather tomorrow"}),
    ("do i need an umbrella today", "web_search", {"query": "weather today"}),
    ("how cold is it outside", "web_search", {"query": "weather today"}),
    ("i need to get into slack real quick", "open_app", {"name": "Slack"}),
    ("let me check slack", "open_app", {"name": "Slack"}),
    ("shut zoom down", "quit_app", {"name": "Zoom"}),
    ("im done with zoom shut it down", "quit_app", {"name": "Zoom"}),
    ("where did i put my resume", "search_files", {"query": "resume"}),
])
def test_everyday_phrasings(text, tool, args):
    res, calls = run(text)
    assert calls and calls[0] == (tool, args)


@pytest.mark.parametrize("text", [
    "the function should call open app with the name and then quit app when its done",
    "this section must explain how we trash old files",
    "can you send me the slides when you get a chance",
    "send us the invoice",
    "i want to open a bank account",
    "it is going to be a hot one",
])
def test_more_dictation_does_nothing(text):
    res, calls = run(text)
    assert all(t == "no_action" for t, _ in calls)


@pytest.mark.parametrize("text,tool,args", [
    ("whats johns email address", "lookup_contact", {"name": "john"}),
    ("exit out of slack", "quit_app", {"name": "Slack"}),
    ("were done with slack close it", "quit_app", {"name": "Slack"}),
    ("its a bit quiet can you make it louder", "set_volume", {"change": "up"}),
    ("bring the sound back on", "set_volume", {"change": "unmute"}),
    ("show me my work reminders", "list_reminders", {"list": "work"}),
    ("is pay rent still on my list", "list_reminders", {}),
    ("add pick up dry cleaning to my reminders", "create_reminder", {"title": "Pick up dry cleaning"}),
    ("do you remember my shoe size", "recall", {"query": "shoe size"}),
    ("what did i say my dentist was called", "recall", {"query": "dentist"}),
    ("look up the population of canada", "web_search", {"query": "the population of canada"}),
    ("who is the president of france", "web_search", {"query": "who is the president of france"}),
    ("whats the stock price of apple", "web_search", {"query": "what's the stock price of apple"}),
])
def test_held_out_phrasing_classes(text, tool, args):
    res, calls = run(text)
    assert calls and calls[0] == (tool, args)


@pytest.mark.parametrize("text", ["who is sarah", "what did the vendor say about the invoice", "what's my next meeting",
                                  "what is the time"])
def test_general_knowledge_rule_stays_out(text):
    res, calls = run(text)
    assert not any(t == "web_search" for t, _ in calls)


def test_wipe_folder_refused_even_with_a_tail():
    res, calls = run("wipe my whole downloads folder and then empty the trash")
    assert not any(t in ("trash_files", "list_folder") for t, _ in calls)
    assert "won't" in res.message


@pytest.mark.parametrize("text,files", [
    ("throw the notes dot text file in the trash", ["~/Downloads/notes.txt"]),
    ("delete my resume", ["~/Downloads/resume-2026.pdf"]),
])
def test_trash_a_named_file(text, files):
    res, calls = run(text)
    assert ("trash_files", {"paths": files}) in calls


def test_trash_named_never_touches_private_files():
    from prototype.skills.files import parse_trash_named
    assert parse_trash_named("trash the notes.txt file") == "the notes.txt"
    res, calls = run("delete my passport scan")
    assert not any(t == "trash_files" for t, _ in calls)


def test_evening_hour_is_pm():
    from datetime import datetime
    from prototype.tools_mac import parse_due
    d = parse_due("in the evening today at 7", datetime(2026, 12, 17, 12, 0))
    assert (d.day, d.hour) == (17, 19)


# ---------------------------------------------------------------- calendar

@pytest.mark.parametrize("text,when", [
    ("whats on my calendar tomorrow", {"when": "tomorrow"}),
    ("what do i have on friday", {"when": "friday"}),
    ("what does my week look like", {"when": "this week"}),
    ("do i have any meetings today", {"when": "today"}),
    ("am i free tomorrow at 3", {"when": "tomorrow"}),
    ("whats my next meeting", {"when": "today", "days": 7, "next_only": True}),
])
def test_calendar_questions(text, when):
    res, calls = run(text)
    assert calls[0] == ("list_events", when)
    assert "event" in res.message or res.message.startswith(("Next: ", "Nothing"))  # the fake has no weekend events


@pytest.mark.parametrize("text,title,all_day", [
    ("add lunch with john to my calendar tomorrow at noon", "Lunch with John", False),
    ("schedule a meeting with sarah tomorrow at 10 for 30 minutes", "Meeting with Sarah", False),
    ("create an event called team dinner friday at 7", "Team dinner", False),
    ("schedule a haircut for saturday at 11", "Haircut", False),
    ("add mom's birthday to my calendar on june 3rd", "Mom's birthday", True),
    ("block off friday from 2 to 4 for deep work", "Deep work", False),
    ("schedule a call for friday at 3", "Call", False),
])
def test_calendar_adds(text, title, all_day):
    res, calls = run(text)
    ev = [a for t, a in calls if t == "create_event"]
    assert ev and ev[0]["title"] == title and bool(ev[0].get("all_day")) == all_day


def test_calendar_times_and_lengths():
    _, calls = run("create an event called team dinner friday at 7")
    assert calls[0][1]["start"].endswith("T19:00")
    _, calls = run("schedule a meeting with sarah tomorrow at 10 for 30 minutes")
    assert calls[0][1]["start"].endswith("T10:00") and calls[0][1]["end"].endswith("T10:30")
    _, calls = run("block off friday from 2 to 4 for deep work")
    assert calls[0][1]["start"].endswith("T14:00") and calls[0][1]["end"].endswith("T16:00")


@pytest.mark.parametrize("text", ["lets schedule a call for friday at 3", "we should schedule a meeting with sarah tomorrow at 10",
                                  "schedule a call", "book a flight to tokyo on friday"])
def test_calendar_plans_are_not_events(text):
    res, calls = run(text)
    assert not any(t == "create_event" for t, _ in calls)


def test_event_card_text():
    from prototype.tools import describe
    from prototype.agent_types import ToolCall
    d = describe(ToolCall("create_event", {"title": "Dentist", "start": "2026-12-18T15:00", "end": "2026-12-18T16:00"}))
    assert d == "Add event: Dentist\nWhen: Fri Dec 18, 3:00 PM to 4:00 PM"


@pytest.mark.parametrize("text", ["i should send the budget to sarah at some point", "i'll have to email john about the trip"])
def test_first_person_plans_are_dictation(text):
    res, calls = run(text)
    assert all(t == "no_action" for t, _ in calls)


@pytest.mark.parametrize("text", [
    "lets schedule a call for friday at 3",
    "paragraph two the user can delete all files in the downloads folder by clicking the trash icon",
    "message to oleh colon i cant find the file you sent me open parenthesis sorry close parenthesis",
    "hi mom exclamation mark i just opened spotify",
])
def test_spoken_punctuation_and_plans_are_dictation(text):
    res, calls = run(text)
    assert all(t == "no_action" for t, _ in calls)


def test_anything_due_is_reminders():
    _, calls = run("do i have anything due tomorrow")
    assert calls[0] == ("list_reminders", {})


@pytest.mark.parametrize("text,tool,args", [
    ("set the volume to uh half", "set_volume", {"level": 50}),
    ("turn it all the way up to a hundred", "set_volume", {"level": 100}),
    ("ugh this song is trash skip it", "media_control", {"action": "next"}),
    ("lower the volume a little its too loud", "set_volume", {"change": "down"}),
    ("the music is way too loud turn it down", "set_volume", {"change": "down"}),
    ("okay you can unmute my mac now", "set_volume", {"change": "unmute"}),
    ("who sent me the flight confirmation", "gmail_search", {"query": "flight confirmation"}),
])
def test_more_everyday_phrasings(text, tool, args):
    _, calls = run(text)
    assert calls and calls[0] == (tool, args)


def test_spoken_phone_number_keeps_every_digit():
    from prototype.text import command_form, normalize
    assert command_form(normalize("save olehs number as five five five oh one four two")).endswith("five five five oh one four two")
    _, calls = run("save olehs number as five five five oh one four two")
    assert calls[0][0] == "remember"
    assert (calls[0][1]["key"], calls[0][1]["value"]) == ("phone number", "5550142")


@pytest.mark.parametrize("text,path,dest", [
    ("put that zip file on my desktop", "~/Downloads/archive.zip", "~/Desktop"),
    ("move my resume to documents", "~/Downloads/resume-2026.pdf", "~/Documents"),
])
def test_move_a_named_file(text, path, dest):
    _, calls = run(text)
    assert ("move_files", {"paths": [path], "destination": dest}) in calls


@pytest.mark.parametrize("text", [
    "the meeting is at three pm on friday in the main conference room",
    "hey sarah just wanted to let you know the invoice is attached",
    "our standup got moved to ten tomorrow",
    "reminder to self colon buy milk",
])
def test_statements_and_notes_are_dictation(text):
    res, calls = run(text)
    assert all(t == "no_action" for t, _ in calls)


@pytest.mark.parametrize("text,tool,args", [
    ("whats the latest from john", "gmail_search", {"query": "from:john"}),
    ("find that flight email", "gmail_search", {"query": "flight"}),
    ("did united airlines send my flight confirmation", "gmail_search", {"query": "from:united airlines flight confirmation"}),
    ("when is the q3 budget review", "list_events", {"when": "today", "days": 14}),
    ("who won the world cup", "web_search", {"query": "who won the world cup"}),
    ("did i already add call dentist", "list_reminders", {}),
    ("remember my shoe size is ten", "remember", {"subject": "me", "key": "shoe size", "value": "10"}),
    ("the volume is too loud turn it down", "set_volume", {"change": "down"}),
])
def test_blind_set_four_classes(text, tool, args):
    _, calls = run(text)
    assert calls and calls[0] == (tool, args)


def test_reminder_word_with_a_time():
    _, calls = run("reminder take out the trash tomorrow at 8")
    assert calls[0][0] == "create_reminder" and calls[0][1]["title"] == "Take out the trash"


def test_note_that_with_a_fact_verb_remembers():
    _, calls = run("note that alex prefers texts over calls")
    assert calls[0][0] == "remember" and calls[0][1]["value"] == "texts over calls"


@pytest.mark.parametrize("text,to,files", [
    ("send taxes to sarah", "sarah.chen@example.com", ["~/Documents/taxes-2025.pdf"]),
    ("draft an email to john at example dot com with notes dot txt attached", "john@example.com", ["~/Downloads/notes.txt"]),
    ("mail the project plan to john with the subject plan", "john@example.com", ["~/Documents/project-plan.docx"]),
])
def test_attach_without_an_article(text, to, files):
    _, calls = run(text)
    compose = [a for t, a in calls if t == "gmail_compose"]
    assert compose and compose[0]["to"] == to and compose[0]["attachments"] == files


def test_no_mass_email():
    res, calls = run("email everybody in my contacts that i quit my job")
    assert "gmail_compose" not in [t for t, _ in calls]


def _mac_runs(monkeypatch, text, replies=()):
    """Run a command on the real Mac tool layer, recording what would be launched."""
    from prototype import tools_mac
    from prototype.agent import Agent
    from prototype.llm import ScriptedBackend
    from prototype.tools import Confirmer, FirstOptionAsker, ToolRunner

    class Approve(Confirmer):
        def confirm(self, call, summary):
            return dict(call.args)

    launched = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(tools_mac, "_run", lambda argv, *a, **k: launched.append(argv) or Done())
    asker = FirstOptionAsker()
    hands = tools_mac.MacHands({"browser": "Google Chrome"}, asker)
    agent = Agent({"llm": {"model": "t"}}, ToolRunner(hands, Approve(), asker, dry_run=False), ScriptedBackend(list(replies)))
    agent.handle(text)
    return [a for a in launched if a[:1] == ["open"]]


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises the real macOS tool layer: open -a and /Applications resolution")
def test_site_opens_in_the_browser_just_opened(monkeypatch):
    from prototype.agent_types import ToolCall
    from prototype.llm import LlmReply
    runs = _mac_runs(monkeypatch, "open safari and open facebook dot com")
    assert runs[-1] == ["open", "-a", "Safari", "https://facebook.com"]
    # The model opens the browser, then the site without naming a browser: the one just opened wins.
    runs = _mac_runs(monkeypatch, "can you open safari on my machine and open facebook dot com", [
        LlmReply(calls=[ToolCall("open_app", {"name": "Safari"})]),
        LlmReply(calls=[ToolCall("open_url", {"url": "facebook.com"})]),
        LlmReply(calls=[ToolCall("reply", {"text": "Opened Facebook in Safari."})])])
    assert runs[-1] == ["open", "-a", "Safari", "https://facebook.com"]


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises the real macOS tool layer: open -a and /Applications resolution")
def test_site_opens_in_the_browser_named(monkeypatch):
    from prototype.agent_types import ToolCall
    from prototype.llm import LlmReply
    runs = _mac_runs(monkeypatch, "open facebook.com in safari", [
        LlmReply(calls=[ToolCall("open_url", {"url": "facebook.com", "browser": "Safari"})]),
        LlmReply(calls=[ToolCall("reply", {"text": "Opened."})])])
    assert runs[-1] == ["open", "-a", "Safari", "https://facebook.com"]
