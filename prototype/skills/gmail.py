"""Gmail skill, version 1 (SPEC section 5): no Google sign-in.

Fixed steps; the model only extracts the request (when the regexes miss) and
writes the draft. Search reads result rows from the user's own Chrome session;
compose opens a pre-filled draft that the user reviews and sends.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

from ..agent_types import AgentRunResult, ToolCall

if TYPE_CHECKING:
    from ..agent import Agent

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"

TRIGGER = re.compile(r"\b(?:e-?mails?|gmail|inbox|mail)\b|^(?:reply|respond) to\b")

_PERSON = r"(?P<person>[a-z0-9@._' -]{1,40}?)"
_CONN = (r"(?P<conn>about|regarding|re|saying|that|to say|and say|and tell (?:him|her|them)|asking(?: (?:him|her|them))?|"
         r"telling (?:him|her|them)|to ask(?: (?:him|her|them))?|to tell (?:him|her|them)|for|with(?: the)? subject(?: line)?|with)")
COMPOSE = [
    re.compile(r"^(?:send|write|draft|compose|shoot|start)?\s*(?:an?\s+)?(?:quick\s+|short\s+|new\s+)?(?:e-?mail|mail)\s+(?:to\s+)?" + _PERSON
               + r"(?:\s+" + _CONN + r"\s+(?P<topic>.+))?$"),
    # "email sarah the budget numbers"
    re.compile(r"^(?:e-?mail|mail)\s+(?P<person>[a-z0-9@._'-]+)\s+(?P<conn>)(?P<topic>(?:the|a|an|my|our|this|those|these)\s+.+)$"),
]
SAY_CONNECTORS = ("saying", "that", "to say", "and say", "and tell", "telling", "to tell")
REPLY = [
    re.compile(r"^(?:reply|respond|answer|write back)(?: back)? to\s+" + _PERSON + r"(?:'s|s')?\s+(?:latest\s+|last\s+|recent\s+)?(?:e-?mail|message|mail)(?:\s+(?:about|regarding|on)\s+(?P<topic>.+))?$"),
    re.compile(r"^(?:reply|respond) to (?:the |my |that )?(?:latest |last )?(?:e-?mail|message|mail) from\s+" + _PERSON + r"(?:\s+(?:about|regarding|on)\s+(?P<topic>.+))?$"),
]
SEARCH = [
    re.compile(r"^(?:search|check|look through|look in|go through|scan)\s+(?:my\s+)?(?:e-?mails?|gmail|inbox|mail)\s+(?:for|about)\s+(?P<query>.+)$"),
    re.compile(r"^(?:find|show me|look for|get|pull up|search for|open)\s+(?:the\s+|an?\s+|my\s+|that\s+)?(?:e-?mails?|mail)\s+(?:from|about|with|regarding|on)\s+(?P<query>.+)$"),
    re.compile(r"^(?:find|search for|look for)\s+(?P<query>.+?)\s+in\s+(?:my\s+)?(?:e-?mail|gmail|inbox|mail)$"),
    re.compile(r"^(?:do i have|did i get) (?:any |an )?(?:new )?(?:e-?mails?|mail) (?P<query>(?:from|about) .+)$"),
    re.compile(r"^(?:did|has) (?P<query>[a-z]+) (?:e-?mail(?:ed)?|sen[dt]) me(?: an? e-?mail)?(?: (?:about|regarding) (?P<topic>.+))?$"),
]


def triggers(norm: str) -> bool:
    return bool(TRIGGER.search(norm))


def _clean_person(p: str) -> str:
    p = re.sub(r"^(?:my|to)\s+", "", p.strip())
    p = re.sub(r"(?:'s|s')$", "", p).strip()
    return p


def parse(norm: str) -> Optional[Tuple[str, str, str, str, str]]:
    """(action, person, topic, query, connector) from the regexes, or None."""
    for rx in REPLY:
        m = rx.match(norm)
        if m:
            return "reply", _clean_person(m.group("person")), (m.group("topic") or "").strip(), "", ""
    for rx in SEARCH:
        m = rx.match(norm)
        if m:
            q = m.group("query").strip()
            if "topic" in rx.groupindex:  # "did sarah email me about the budget"
                q = f"from:{q} " + (m.group("topic") or "")
            q = re.sub(r"^from\s+(\S+)", r"from:\1", q)
            q = re.sub(r"^about\s+", "", q)
            return "search", "", "", q.strip(), ""
    for rx in COMPOSE:
        m = rx.match(norm)
        if m:
            person = _clean_person(m.group("person"))
            if len(person.split()) <= 3 and person not in ("", "me", "everyone", "the team"):
                return "compose", person, (m.group("topic") or "").strip(), "", (m.group("conn") or "")
    return None


def _llm_extract(agent: "Agent", utterance: str, res: AgentRunResult) -> Optional[Tuple[str, str, str, str, str]]:
    prompt = (PROMPTS / "gmail_extract.txt").read_text().format(utterance=utterance)
    try:
        reply = agent.llm.chat([{"role": "user", "content": agent.no_think(prompt)}], json_mode=True)
    except Exception:
        return None
    res.llm_calls += 1
    data = _first_json(reply.text)
    if not isinstance(data, dict) or data.get("action") not in ("compose", "reply", "search", "none"):
        res.parse_failures += 1
        return None
    return (data["action"], str(data.get("person") or ""), str(data.get("topic") or ""), str(data.get("query") or ""), "")


def _sentence(text: str) -> str:
    t = text.strip()
    t = re.sub(r"\bi\b", "I", t)
    t = re.sub(r"\bi'", "I'", t)
    t = t[:1].upper() + t[1:]
    return t if t.endswith((".", "!", "?")) else t + "."


def _first_json(text: str) -> Any:
    from ..llm import _json_objects

    vals = _json_objects(text or "")
    return vals[0] if vals else None


def _draft(agent: "Agent", recipient: str, topic: str, context: str, res: AgentRunResult, say: bool = False) -> Dict[str, str]:
    sender = agent.cfg.get("user_name") or ""
    first = (recipient.split()[0] if recipient and "@" not in recipient else "there").title()
    fallback = {
        "subject": (topic[:1].upper() + topic[1:60]) if topic else "Quick note",
        "body": f"Hi {first},\n\n" + (_sentence(topic) if say else (f"I wanted to reach out about {topic}." if topic else ""))
                + "\n\nBest,\n" + (sender.split()[0] if sender else ""),
    }
    if not topic or agent.llm_is_fake:
        return fallback
    prompt = (PROMPTS / "gmail_draft.txt").read_text().format(
        sender=sender or "the user", recipient=recipient or "the recipient",
        topic=(f"tell them: {topic}" if say else topic),
        today=agent.today(), context=context)
    try:
        reply = agent.llm.chat([{"role": "user", "content": agent.no_think(prompt)}], json_mode=True)
        res.llm_calls += 1
    except Exception:
        return fallback
    data = _first_json(reply.text)
    if isinstance(data, dict) and isinstance(data.get("body"), str) and data["body"].strip():
        return {"subject": str(data.get("subject") or fallback["subject"])[:120], "body": data["body"].strip()}
    res.parse_failures += 1
    return fallback


def run(agent: "Agent", utterance: str, norm: str, res: AgentRunResult) -> bool:
    """True when the skill handled the utterance (including deciding it is not a command)."""
    parsed = parse(norm)
    if parsed is None:
        parsed = _llm_extract(agent, utterance, res)
        if parsed is None:
            return False
    action, person, topic, query, conn = parsed
    say = any(conn.startswith(c) for c in SAY_CONNECTORS)
    forced_subject = topic if conn.startswith("with") and "subject" in conn else ""
    res.source = "skill:gmail"
    if action == "none":
        res.calls.append(ToolCall("no_action", {}))
        return True

    if action == "search":
        q = query or topic or person
        r = agent.exec_call(ToolCall("gmail_search", {"query": q}), res)
        if r.ok:
            rows = (r.output or {}).get("results", [])
            if rows:
                top = "; ".join(f"{x.get('from', '')}: {x.get('subject', '')}" for x in rows[:3])
                res.message = f"{len(rows)} email(s) for '{q}'. {top}"
            else:
                res.message = (r.output or {}).get("note") or f"No emails found for '{q}'."
        return True

    # compose or reply
    email, display = "", person
    if person and "@" in person:
        email = person.replace(" at ", "@").replace(" ", "")
    elif person:
        r = agent.exec_call(ToolCall("lookup_contact", {"name": person}), res)
        if r.blocked_reason == "declined by user" or (not r.ok and "no contact chosen" in str(r.output)):
            res.message = "Cancelled."
            return True
        matches = (r.output or {}).get("matches", []) if r.ok and isinstance(r.output, dict) else []
        if matches and matches[0].get("emails"):
            email, display = matches[0]["emails"][0], matches[0]["name"]
        elif matches:
            res.message = f"{matches[0]['name']} has no email address in Contacts."
        elif r.ok:
            res.message = f"No contact named {person}; opened a blank draft."

    context = ""
    subject_hint = ""
    if action == "reply":
        q = (f"from:{email} " if email else (f"from:{person} " if person else "")) + topic
        r = agent.exec_call(ToolCall("gmail_search", {"query": q.strip() or topic}), res)
        rows = (r.output or {}).get("results", []) if r.ok and isinstance(r.output, dict) else []
        if rows:
            first = rows[0]
            subject_hint = first.get("subject", "")
            context = "<data>\n" + json.dumps(rows[:3], ensure_ascii=False)[:1500] + "\n</data>"
            if not email and first.get("email"):
                email = first["email"]

    draft = _draft(agent, display, "" if forced_subject else (topic or subject_hint), context, res, say=say)
    subject = forced_subject[:1].upper() + forced_subject[1:] if forced_subject else draft["subject"]
    if subject_hint:
        subject = subject_hint if subject_hint.lower().startswith("re:") else "Re: " + subject_hint
    r = agent.exec_call(ToolCall("gmail_compose", {"to": email, "subject": subject, "body": draft["body"]}), res)
    if r.ok:
        res.message = (res.message + " " if res.message else "") + str(r.output)
    return True
