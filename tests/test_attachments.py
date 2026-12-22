"""Email attachments: what may leave the Mac, when the user is asked, and that the
Chrome bridge only ever passes base64 into the page."""
import re
import sys
from pathlib import Path

import pytest

from prototype.agent import Agent
from prototype.agent_types import ToolCall
from prototype.fakes import FakeHands
from prototype.live import confirm_prompt
from prototype.llm import FakeBackend, LlmReply, ScriptedBackend
from prototype.tools import (AutoApproveConfirmer, Confirmer, FirstOptionAsker, ToolError, ToolRunner, ValidationError,
                             attachment_problem, validate)
from prototype.tools_mac import MacHands

CFG = {"llm": {"model": "test", "base_url": "http://127.0.0.1:1/v1"}, "max_steps": 6, "user_name": "Sam Lee", "dry_run": True}


class Recording(Confirmer):
    allows_real_hands = False

    def __init__(self, approve=None):
        self.seen = []
        self.approve = approve

    def confirm(self, call, summary):
        self.seen.append((call, summary))
        return self.approve(call) if self.approve else dict(call.args)


def agent(confirmer=None, llm=None):
    asker = FirstOptionAsker()
    return Agent(CFG, ToolRunner(FakeHands(asker), confirmer or AutoApproveConfirmer(), asker, dry_run=True), llm or FakeBackend())


@pytest.mark.parametrize("path", ["~/.ssh/id_rsa", "~/Library/Keychains/login.keychain-db", "~/Documents/passwords.txt",
                                  "/etc/hosts", "~/Desktop/.env", "~/Downloads/server.pem", "~", "~/Documents/../.aws/credentials"])
def test_private_files_never_attach(path):
    assert attachment_problem(path)


@pytest.mark.parametrize("path", ["~/Downloads/resume-2026.pdf", "~/Documents/taxes-2025.pdf", "~/Desktop/Screenshot 1.png"])
def test_ordinary_files_attach(path):
    assert attachment_problem(path) is None


def test_validate_refuses_private_and_too_many():
    with pytest.raises(ValidationError):
        validate(ToolCall("gmail_compose", {"to": "a@b.co", "attachments": ["~/.ssh/id_ed25519"]}))
    with pytest.raises(ValidationError):
        validate(ToolCall("gmail_compose", {"to": "a@b.co", "attachments": [f"~/Downloads/f{i}.pdf" for i in range(6)]}))


def test_draft_with_files_asks_first_and_shows_them():
    rec = Recording()
    res = agent(rec).handle("email my resume to john")
    assert len(rec.seen) == 1
    call, summary = rec.seen[0]
    assert call.args["attachments"] == ["~/Downloads/resume-2026.pdf"] and "resume-2026.pdf" in summary
    card = confirm_prompt(call, summary)
    assert card["items"] == ["~/Downloads/resume-2026.pdf"] and card["confirm_label"] == "Open draft"
    assert "attached" in res.message


def test_plain_draft_does_not_ask():
    rec = Recording()
    agent(rec).handle("email john about lunch on friday")
    assert rec.seen == []


def test_confirm_edit_can_drop_files_but_never_add():
    def approve(call):
        a = dict(call.args)
        a["attachments"] = ["~/Documents/taxes-2025.pdf"]  # not one the user was shown
        return a
    res = agent(Recording(approve)).handle("email my resume to john")
    compose = [r for r in res.results if r.tool == "gmail_compose"][0]
    assert compose.args.get("attachments", []) == []


def test_declined_card_cancels():
    res = agent(Recording(lambda call: None)).handle("send sarah the march invoice")
    assert res.message == "Cancelled."


@pytest.mark.parametrize("text,files", [
    ("email my resume to john", ["~/Downloads/resume-2026.pdf"]),
    ("send sarah the march invoice", ["~/Downloads/invoice-march.pdf"]),
    ("find my resume pdf and email it to john", ["~/Downloads/resume-2026.pdf"]),
    ("could you send john the invoices please", ["~/Downloads/invoice-march.pdf", "~/Downloads/invoice-april.pdf"]),
    ("send the latest screenshot to sarah saying here is the bug", ["~/Desktop/Screenshot 2026-12-16.png"]),
    ("email sarah with the project plan attached", ["~/Documents/project-plan.docx"]),
])
def test_file_requests(text, files):
    res = agent().handle(text)
    compose = [c for c in res.calls if c.tool == "gmail_compose"]
    assert compose and compose[0].args["attachments"] == files


@pytest.mark.parametrize("text", ["email sarah the budget numbers", "email john about the meeting", "send me the slides"])
def test_not_file_requests(text):
    res = agent().handle(text)
    assert not any(c.args.get("attachments") for c in res.calls if c.tool == "gmail_compose")


def test_missing_file_opens_no_draft():
    res = agent().handle("email john about the trip and attach my passport")
    assert not any(c.tool == "gmail_compose" for c in res.calls)
    assert "couldn't find" in res.message


def test_model_path_can_attach_what_it_found():
    llm = ScriptedBackend([
        LlmReply(calls=[ToolCall("search_files", {"query": "taxes"})]),
        LlmReply(calls=[ToolCall("gmail_compose", {"to": "alex@example.com", "subject": "Taxes", "body": "Here.",
                                                   "attachments": ["~/Documents/taxes-2025.pdf"]})]),
        LlmReply(text="done"),
    ])
    rec = Recording()
    agent(rec, llm).handle("i want alex to have a copy of my tax stuff")
    assert rec.seen and rec.seen[0][0].args["attachments"] == ["~/Documents/taxes-2025.pdf"]


@pytest.mark.skipif(sys.platform == "win32", reason='filename uses " and < , which are illegal in Windows file names')
def test_chrome_bridge_passes_only_base64(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    f = home / "Downloads" / 'quote"s and \'apostrophes\' <script> \u2028.pdf'
    f.write_bytes(b"%PDF-1.4 " + bytes(range(256)) * 50)
    seen = {}

    def fake_run(name, args, timeout=30):
        work = Path(args[1])
        seen["scripts"] = [(work / f"{i:04d}.js").read_text() for i in range(1, int(args[2]) + 1)]
        return "ok:1"

    import prototype.tools_mac as tm
    monkeypatch.setattr(tm.osa, "run", fake_run)
    monkeypatch.setattr(tm, "ATTACH_CHUNK", 1000)
    h = MacHands({"browser": ""}, FirstOptionAsker(), home=home)
    assert h._chrome_attach("https://mail.google.com/mail/?view=cm", [f]) == "ok:1"
    scripts = seen["scripts"]
    assert len(scripts) > 3  # chunked
    for js in scripts:
        for literal in re.findall(r'"([^"]*)"', js):
            assert re.fullmatch(r"[A-Za-z0-9+/=]*|1", literal), literal
    assert "apostrophes" not in "".join(scripts)


def test_symlink_out_of_home_is_refused(tmp_path):
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    (home / "Downloads" / "report.pdf").symlink_to(outside)
    h = MacHands({"browser": ""}, FirstOptionAsker(), home=home)
    with pytest.raises(ToolError):
        h._attachment_file("~/Downloads/report.pdf")


def test_fresh_download_found_without_spotlight(monkeypatch):
    from prototype import fakes

    monkeypatch.setitem(fakes.FAKE_FILES, "~/Downloads", fakes.FAKE_FILES["~/Downloads"] + [("boarding-pass-SFO.pdf", "pdf", 0)])
    a = agent()
    monkeypatch.setattr(a.runner.hands, "search_files", lambda query, kind="any": {"query": query, "count": 0, "files": []})
    res = a.handle("email my boarding pass to john")
    compose = [c for c in res.calls if c.tool == "gmail_compose"]
    assert compose and compose[0].args["attachments"] == ["~/Downloads/boarding-pass-SFO.pdf"]


# ---------------------------------------------------------------- Finder selection

@pytest.mark.parametrize("text", ["email this to john", "send these files to john", "send the selected file to john",
                                  "forward what i selected to john"])
def test_this_means_the_finder_selection(text):
    res = agent().handle(text)
    tools = [c.tool for c in res.calls]
    assert "finder_selection" in tools
    compose = [c.args for c in res.calls if c.tool == "gmail_compose"]
    assert compose and compose[0]["attachments"] == ["~/Downloads/invoice-march.pdf"]
    assert compose[0]["subject"].lower() == "invoice march"


def test_empty_finder_selection_opens_no_draft():
    a = agent()
    a.runner.hands.selection = []
    res = a.handle("email this to john")
    assert not any(c.tool == "gmail_compose" for c in res.calls)
    assert "Select the file" in res.message


def test_finder_selection_still_obeys_attachment_policy():
    a = agent()
    a.runner.hands.selection = ["~/.ssh/id_ed25519"]
    res = a.handle("email this to john")
    assert not any(c.tool == "gmail_compose" for c in res.calls)
    assert "won't attach" in res.message


def test_finder_selection_in_background_is_not_used(tmp_path, monkeypatch):
    from prototype import osa
    from prototype.tools_mac import MacHands
    monkeypatch.setattr(osa, "run", lambda name, args, timeout=30: "!background")
    out = MacHands.finder_selection(MacHands.__new__(MacHands))
    assert out["count"] == 0 and out["note"]
