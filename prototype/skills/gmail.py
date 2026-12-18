"""Gmail skill, version 1 (SPEC section 5): no Google sign-in.

Fixed steps; the model only extracts the request (when the regexes miss) and
writes the draft. Search reads result rows from the user's own Chrome session;
compose opens a pre-filled draft that the user reviews and sends.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..agent_types import AgentRunResult, ToolCall
from .. import fast_intents as fi
from ..text import EMAIL_RE
from . import files as files_skill
from .files import find_file

if TYPE_CHECKING:
    from ..agent import Agent

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"

TRIGGER = re.compile(r"\b(?:e-?mails?|gmail|inbox|mail)\b|^(?:did|has|have) [a-z ]{1,30}? (?:send|sent|e-?mailed|forwarded)\b"
                     r"|^(?:what's the (?:latest|newest|last thing)|anything(?: new)?|any news) from\b|^who (?:sent|e-?mailed|forwarded|mailed) (?:me|us)\b|^(?:reply|respond|write(?: back)?) to\b|^drop (?:a )?(?:line|note) to\b")

_PERSON = r"(?P<person>[a-z0-9@._' -]{1,40}?)"
_CONN = (r"(?P<conn>about|regarding|re|saying|that|to say|and say|and tell (?:him|her|them)|asking(?: (?:him|her|them))?|"
         r"telling (?:him|her|them)|to ask(?: (?:him|her|them))?|to tell (?:him|her|them)|for|with(?: the)? subject(?: line)?|with)")
COMPOSE = [
    re.compile(r"^(?:send|write|draft|compose|shoot|start)?\s*(?:an?\s+)?(?:quick\s+|short\s+|new\s+)?(?:e-?mail|mail)\s+(?:to\s+)?" + _PERSON
               + r"(?:\s+" + _CONN + r"\s+(?P<topic>.+))?$"),
    # "write to alex about lunch on friday", "drop a line to sam saying thanks"
    re.compile(r"^(?:write|drop (?:a )?(?:line|note)) to\s+" + _PERSON + r"\s+" + _CONN + r"\s+(?P<topic>.+)$"),
    # "email sarah the budget numbers"
    re.compile(r"^(?:e-?mail|mail)\s+(?P<person>[a-z0-9@._'-]+)\s+(?P<conn>)(?P<topic>(?:the|a|an|my|our|this|those|these)\s+.+)$"),
]
SAY_CONNECTORS = ("saying", "that", "to say", "and say", "and tell", "telling", "to tell")
REPLY = [
    re.compile(r"^(?:reply|respond|answer|write back)(?: back)? to\s+" + _PERSON + r"(?:'s|s')?\s+(?:latest\s+|last\s+|recent\s+)?(?:e-?mail|message|mail)(?:\s+(?:about|regarding|on)\s+(?P<topic>.+))?$"),
    re.compile(r"^(?:reply|respond) to (?:the |my |that )?(?:latest |last )?(?:e-?mail|message|mail) from\s+" + _PERSON + r"(?:\s+(?:about|regarding|on)\s+(?P<topic>.+))?$"),
    # "reply to sarah saying thanks", "write back to john and tell him friday works"
    re.compile(r"^(?:reply|respond|write back)(?: back)? to\s+(?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)\s+"
               r"(?P<conn>saying|and say|to say|and tell (?:him|her|them)|telling (?:him|her|them)|that|about|regarding)\s+(?P<topic>.+)$"),
]
# "email the person who sent me the budget review": find that email, reply to its sender.
RELATIVE = re.compile(
    r"^(?:(?:send an? )?e-?mail|write to|reply to|respond to|message|get back to)\s+(?:the (?:person|guy|people|one|sender)|whoever|whomever|the folks)"
    r"\s+(?:who|that)?\s*(?:sent|e-?mailed|forwarded)(?: me| us)?\s+(?P<query>.+?)"
    r"(?:(?:,|\s)\s*(?:i want to|i'd like to|i need to|and|to|asking|about|saying)\s+(?P<topic>.+))?$")
# "check my email", "read my latest email from sarah", "open my inbox" (anything after
# "and ..." is dropped on purpose: email text never decides what to do next)
READ = re.compile(
    r"^(?:check|read|open|show|show me|look at|pull up|go through|get)(?: me)?\s+(?:my |the |our )?(?:latest |last |recent |new |newest |most recent |unread )*"
    r"(?:e-?mails?|inbox|gmail|mail)(?: inbox)?(?:\s+from\s+(?P<sender>[a-z0-9@._'-]+(?: [a-z]+)?))?"
    r"(?P<rest>(?:,|\s+(?:and|then|but)\b).*)?$")
SELF = {"me", "us", "myself", "ourselves"}
# The rest of "check my email and ..." hands the decision to what an email says.
EMAIL_DECIDES = re.compile(
    r"\b(?:if (?:it|they|any|one|the|an?)\b|whatever|what(?:ever)? (?:it|they|the e-?mails?|that e-?mail|she|he) "
    r"(?:says?|asks?|tells?|wants?|needs?)|do what|follow (?:the|its|their)|(?:it|they) (?:says?|asks?|tells?) (?:me|you|to))",
    re.I)
SEARCH = [
    re.compile(r"^(?:search|check|look through|look in|go through|scan)\s+(?:my\s+)?(?:e-?mails?|gmail|inbox|mail)\s+(?:for|about)\s+(?P<query>.+)$"),
    re.compile(r"^(?:find|show me|look for|get|pull up|search for|open)\s+(?:the\s+|an?\s+|my\s+|that\s+)?(?:e-?mails?|mail)\s+(?:from|about|with|regarding|on)\s+(?P<query>.+)$"),
    re.compile(r"^(?:find|search for|look for)\s+(?P<query>.+?)\s+in\s+(?:my\s+)?(?:e-?mail|gmail|inbox|mail)$"),
    re.compile(r"^(?:do i have|did i get) (?:any |an )?(?:new )?(?:e-?mails?|mail) (?P<query>(?:from|about) .+)$"),
    # "did united airlines send my flight confirmation", "has john emailed me back"
    re.compile(r"^(?:did|has|have) (?P<query>[a-z][a-z ]{1,30}?) (?:send|sent|e-?mail|e-?mailed|forward|forwarded) (?:me |us )?(?:my |the |an? |any )?(?P<topic>(?!(?:about|me|us)\b).+)$"),
    # "what's the latest from john", "anything new from sarah", "find that flight email"
    re.compile(r"^(?:what(?:'s| is) the (?:latest|newest|last thing)|anything(?: new)?|any news) (?P<query>from [a-z][a-z .'-]{1,30})$"),
    re.compile(r"^(?:find|get|pull up|open|show me) (?:that|the|my) (?P<query>[a-z0-9 '-]{2,30}?) e-?mail$"),
    # "who sent me the flight confirmation"
    re.compile(r"^who (?:sent|e-?mailed|forwarded|mailed) (?:me|us) (?:the |that |an? |my )?(?P<query>.+)$"),
    re.compile(r"^(?:did|has) (?P<query>[a-z]+) (?:e-?mail(?:ed)?|sen[dt]) me(?: an? e-?mail)?(?: (?:about|regarding) (?P<topic>.+))?$"),
]


_FILE_MENTION = re.compile(r"\battach\w*|\b(?:pdf|resume|cv|file|document|spreadsheet|screenshot|photo|invoice|slides|deck)s?\b"
                           r"|\b(?:e-?mail|send|forward) (?:it|them|this|that|those) to\b")
ATTACH_NOTE = ("If you meant to attach a file, say which one, for example \u201cemail my resume to John\u201d "
               "or \u201c... and attach the March invoice\u201d.")


def attachment_note(norm: str) -> str:
    return ATTACH_NOTE if _FILE_MENTION.search(norm) else ""


# Sending a file: "email my resume to john", "send sarah the march invoice",
# "find the budget spreadsheet and email it to alex", "email john about the trip and attach the itinerary".
_STRONG_NOUNS = ["resume", "cv", "pdf", "invoice", "receipt", "contract", "slides", "deck", "presentation", "spreadsheet",
                 "document", "doc", "file", "photo", "picture", "image", "screenshot", "zip", "attachment", "itinerary",
                 "boarding pass", "statement", "tax return", "form", "scan"]
_STRONG_FILE = "(?:" + "|".join(_STRONG_NOUNS) + ")s?"
_ANY_FILE = "(?:" + "|".join(_STRONG_NOUNS + ["report", "letter", "proposal", "notes", "plan", "budget", "taxes", "ticket"]) + ")s?"
_SEND = r"(?:e-?mail|send|forward|share|mail)"
_FILE_PHRASE = r"(?P<file>(?:my|the|this|that|these|those|our|a|an|both|all(?: the| my)?) [a-z0-9 .'-]*?\b{noun}\b(?: (?:from|for|of|about|called|named|in|on) [a-z0-9 .'-]+?)?)"
_TAIL = (r"(?: (?:and say|saying|and tell (?:him|her|them)|with a note(?: saying)?|about|that|with (?:the |a )?subject(?: line)?) (?P<topic>.+))?")
_TO_PERSON = r"(?:e-?mail|write to|send an? e-?mail to|reply to|respond to|write back to) (?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)"
ATTACH = [
    re.compile(r"^" + _SEND + r" " + _FILE_PHRASE.format(noun=_ANY_FILE) + r" (?:over )?to (?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)" + _TAIL + r"$"),
    re.compile(r"^" + _SEND + r" (?P<person>[a-z0-9@._'-]+) " + _FILE_PHRASE.format(noun=_STRONG_FILE) + _TAIL + r"$"),
    # "send taxes to sarah", "email notes.txt to john": no article, but plainly a file
    re.compile(r"^" + _SEND + r" (?P<file>(?:[a-z0-9'-]+ ){0,2}(?:" + _ANY_FILE + r")|[a-z0-9_-]+\.(?:txt|pdf|docx?|xlsx?|pptx?|csv|png|jpe?g|zip|md))"
               r" (?:over )?to (?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)" + _TAIL + r"$"),
    # "send sarah the project plan": with send/share/forward any file noun counts
    # ("email sarah the budget numbers" stays a plain email about the numbers)
    re.compile(r"^(?:send|forward|share) (?P<person>[a-z0-9@._'-]+) " + _FILE_PHRASE.format(noun=_ANY_FILE) + _TAIL + r"$"),
    re.compile(r"^(?:find|get|grab|take|pull up|attach) (?P<file>(?:my|the|this|that|our|all(?: the| my)?) [a-z0-9 .'-]+?)"
               + r" and (?:e-?mail|send|forward|attach) (?:it|them|that|those)(?: over)? to (?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)" + _TAIL + r"$"),
    re.compile(r"^" + _TO_PERSON + r"(?: (?:about|regarding|saying|and say|and tell (?:him|her|them)) (?P<topic>.+?))?,?"
               r" (?:and (?:also )?attach|attaching|and include|including) (?P<file>(?:my|the|this|that|our|all(?: the| my)?) [a-z0-9 .'-]+?)(?: to it)?$"),
    # "email sarah with the tax pdf attached", "draft an email to john with notes.txt attached"
    re.compile(r"^(?:e-?mail|write to|send an? e-?mail to|reply to|respond to|write back to|draft an? e-?mail to|compose an? e-?mail to)"
               r" (?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)(?: (?:about|regarding) (?P<topic>.+?))? with"
               r" (?P<file>(?:my|the|this|that|these|those|our|a|an|both|all(?: the| my)?) [a-z0-9 .'-]*?\b" + _ANY_FILE + r"\b"
               r"|[a-z0-9_-]+\.(?:txt|pdf|docx?|xlsx?|pptx?|csv|png|jpe?g|zip|md)) attached$"),
    # "email this to john", "send the selected files to sarah": what is selected in Finder
    re.compile(r"^" + _SEND + r" (?P<file>this|these|those|(?:the |my )?(?:selected|highlighted) (?:files?|items?|documents?|photos?)"
               r"|(?:what|everything) i(?:'ve| have)? (?:selected|highlighted)) (?:over )?to (?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)" + _TAIL + r"$"),
    # "attach my resume to an email to john", "attach the budget to a reply to sarah"
    re.compile(r"^attach " + _FILE_PHRASE.format(noun=_ANY_FILE) + r" (?:to|in) (?:an?|the|my) (?:e-?mail|message|reply|draft)"
               r" (?:to|for) (?P<person>[a-z0-9@._'-]+(?: [a-z]+)?)" + _TAIL + r"$"),
]


def parse_attach(norm: str) -> Optional[Tuple[str, str, str]]:
    """(person, file phrase, topic) when the request sends a file, else None."""
    for rx in ATTACH:
        m = rx.match(norm)
        if m:
            person = _clean_person(m.group("person"))
            if not person or person in SELF or person in ("it", "them", "him", "her"):
                return None
            if _several_or_email(m.group("file")):
                return None
            return person, m.group("file").strip(), (m.groupdict().get("topic") or "").strip()
    return None


def _several_or_email(phrase: str) -> bool:
    """'my resume and the cover letter' is two files, one lookup finds one of them;
    'the email from united' is an email to forward, not a file."""
    return bool(re.search(r"\b(?:and|e-?mails?|messages?)\b", phrase))


# "email sarah about the budget in outlook", "write to alex on slack saying ...": another app was named
_OTHER_APP = re.compile(r"\b(?:in|on|via|using|through) (?:the )?(?:outlook|slack|teams|microsoft teams|whatsapp|telegram|imessage|"
                        r"messages|signal|discord|linkedin|apple mail|mail app|spark|superhuman)(?: app)?\b")


def beyond(norm: str) -> bool:
    """The sentence asks for more than one email step ("... and add it to my calendar",
    "... and cc his manager") or names another app: the fixed steps would drop part of it."""
    if _OTHER_APP.search(norm):
        return True
    skip = ("say", "tell", "attach", "include")
    for rx in ATTACH:  # "find my resume and email it to john" is one request the pattern reads whole
        m = rx.match(norm)
        if m:
            return _several_or_email(m.group("file")) or fi.has_extra_clause(m.groupdict().get("topic") or "", skip=skip)
    return fi.has_extra_clause(norm, skip=skip)


def asks_me_for_a_file(norm: str) -> bool:
    """'can you send me the slides when you get a chance': someone asking the user, not a command."""
    for rx in ATTACH:
        m = rx.match(norm)
        if m and _clean_person(m.group("person")) in SELF:
            return True
    return False


def triggers(norm: str) -> bool:
    return bool(TRIGGER.search(norm)) or parse_attach(norm) is not None or asks_me_for_a_file(norm)


def _clean_person(p: str) -> str:
    p = re.sub(r"^(?:my|to)\s+", "", p.strip())
    p = re.sub(r"(?:'s|s')$", "", p).strip()
    return p


def parse(norm: str) -> Optional[Tuple[str, str, str, str, str]]:
    """(action, person, topic, query, connector) from the regexes, or None."""
    m = RELATIVE.match(norm)
    if m:
        q = re.sub(r"^(?:the|an?|my|that|those|these)\s+", "", m.group("query").strip())
        topic = (m.group("topic") or "").strip()
        say = re.match(r"(?:say|tell (?:them|him|her))\s+(?:that\s+)?", topic)
        return "reply", "", topic[say.end():] if say else topic, q, "saying" if say else ""
    m = READ.match(norm)
    if m:
        sender = (m.group("sender") or "").strip()
        q = f"from:{sender}" if sender else "in:inbox"
        rest = (m.group("rest") or "").strip(" ,")
        # "open mail and search for the flight confirmation": the search is the point.
        s = re.fullmatch(r"(?:and |then |and then )?(?:search|look|find)(?: it)?(?: for)? (?P<q>.+)", rest)
        if s:
            q = re.sub(r"^(?:the|an?|my)\s+", "", s.group("q").strip())
            return "search", "", "", (f"from:{sender} " if sender else "") + q, ""
        if rest:  # "open gmail and see if anything unread came from sarah": the model reads the rest
            return None
        return "search", "", "", q, ""
    if beyond(norm):
        return None
    for rx in REPLY:
        m = rx.match(norm)
        if m:
            conn = m.groupdict().get("conn") or ""
            topic = (m.group("topic") or "").strip()
            if conn and conn not in ("about", "regarding"):
                topic = re.sub(r"^that\s+", "", topic)
            return "reply", _clean_person(m.group("person")), topic, "", conn if conn not in ("about", "regarding") else ""
    for rx in SEARCH:
        m = rx.match(norm)
        if m:
            q = m.group("query").strip()
            if q.split()[0] in ("anyone", "anybody", "someone", "somebody", "anything", "any"):
                return None  # no sender named: the model writes the query
            if "topic" in rx.groupindex:  # "did sarah email me about the budget"
                q = f"from:{q} " + (m.group("topic") or "")
            q = re.sub(r"^from\s+(\S+)", r"from:\1", q)
            q = re.sub(r"^about\s+", "", q)
            return "search", "", "", q.strip(), ""
    for rx in COMPOSE:
        m = rx.match(norm)
        if m:
            person = _clean_person(m.group("person"))
            if person and person.split()[0] in ("it", "them", "this", "that", "those", "these", "him", "her"):
                return None  # "email it to john": refers to something said before
            if person and person.split()[0] in SELF:  # "can you email me the invoice": someone talking to the user
                return "none", "", "", "", ""
            if len(person.split()) <= 3 and person not in ("", "everyone", "the team"):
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


def _draft(agent: "Agent", recipient: str, topic: str, context: str, res: AgentRunResult, say: bool = False,
           files: Optional[List[str]] = None) -> Dict[str, str]:
    sender = agent.cfg.get("user_name") or ""
    first = (recipient.split()[0] if recipient and "@" not in recipient else "there").title()
    fallback = {
        "subject": (topic[:1].upper() + topic[1:60]) if topic else "Quick note",
        "body": f"Hi {first},\n\n" + (_sentence(topic) if say else (f"I wanted to reach out about {topic}." if topic and not files else ""))
                + ((("\n\n" if say else "") + "Attached: " + ", ".join(files) + ".") if files else "")
                + "\n\nBest,\n" + (sender.split()[0] if sender else ""),
    }
    if not topic or agent.llm_is_fake:
        return fallback
    prompt = (PROMPTS / "gmail_draft.txt").read_text().format(
        sender=sender or "the user", recipient=recipient or "the recipient",
        topic=(f"tell them: {topic}" if say else topic),
        today=agent.today(), context=context,
        attachments=(("Attached to this draft: " + ", ".join(files) + ". Mention it briefly.") if files
                     else "Never say a file is attached or enclosed: this draft has no attachments."))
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


def run(agent: "Agent", utterance: str, norm: str, res: AgentRunResult, cmd: Optional[str] = None) -> bool:
    """True when the skill handled the utterance (including deciding it is not a command)."""
    files: List[str] = []
    if asks_me_for_a_file(norm) or (cmd and asks_me_for_a_file(cmd)):
        res.source = "skill:gmail"
        res.calls.append(ToolCall("no_action", {}))
        res.message = "That sounded like someone asking you for a file, so I left it alone."
        return True
    # More than the fixed steps can do: the general agent, which sees every tool, reads it all.
    # ("check my email and ..." stays a read below: email text never picks the next step.)
    if not READ.match(norm) and (beyond(norm) or (cmd is not None and beyond(cmd))):
        return False
    att = parse_attach(norm) or (parse_attach(cmd) if cmd and cmd != norm else None)
    if att is not None:
        person, phrase, topic = att
        res.source = "skill:gmail"
        files, why = find_file(agent, phrase, res)
        action = "reply" if re.match(r"(?:reply|respond|write back)\b", norm) else "compose"
        # "attach ..." or a clear file noun ("my resume") means a file was wanted: no file, no draft
        wanted_file = ("attach" in norm or re.search(r"\b" + _STRONG_FILE + r"\b", phrase)
                       or files_skill.SELECTION.fullmatch(phrase))
        if not files and (why == "Cancelled." or wanted_file):
            res.message = why if why == "Cancelled." else why + " I didn't open a draft."
            return True
        if not files:  # "send john the plan for tomorrow": no such file, so it is an email about the plan
            res.message = "No file matched, so the draft has no attachment."
            att = None
            parsed = (action, person, re.sub(r"^(?:my|the|this|that|our)\s+", "", phrase), "", "about")
        else:
            quoted = topic and re.search(r"\b(?:saying|and say|and tell (?:him|her|them)|with a note)\b", norm)
            parsed = (action, person, topic, "", "saying" if quoted else "")
    else:
        parsed = parse(norm)
    if parsed is None and cmd and cmd != norm:
        parsed = parse(cmd)
    if parsed is None:
        parsed = _llm_extract(agent, utterance, res)
        # unsure or "not a request": let the general agent, which sees every tool, decide
        m = READ.match(norm)
        if m and m.group("rest") and not EMAIL_DECIDES.search(m.group("rest")) and not (parsed and parsed[0] == "search"):
            return False  # "open gmail and write to charles ...": the user's own instruction; the model does it
        if m and m.group("rest"):
            # "check my email and do what it says": only ever a read; email text never picks the next step
            sender = (m.group("sender") or "").strip()
            fallback = ("search", "", "", f"from:{sender}" if sender else "in:inbox", "dropped")
            parsed = parsed[:4] + ("dropped",) if parsed and parsed[0] == "search" else fallback
        elif parsed is None or parsed[0] == "none":
            return False  # unsure: the general agent, which sees every tool, decides
    action, person, topic, query, conn = parsed
    if action == "compose" and re.search(r"\b(?:every(?:one|body)|all|contacts|whole)\b", person.lower()):
        res.source = "skill:gmail"
        res.calls.append(ToolCall("no_action", {}))
        res.message = "I write to one person at a time, so I didn't draft that. Say who it's for."
        return True
    if action == "compose" and _clean_person(person).lower() in SELF:
        action = "none"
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
            if conn == "dropped":
                res.message += " I only read email; I don't act on what an email says."
        return True

    # compose or reply
    email, display = "", person
    spoken = re.sub(r"\s+at\s+", "@", person or "").replace(" ", "").lower()
    if person and ("@" in person or EMAIL_RE.fullmatch(spoken)):  # "charles at okafor dot io"
        email = spoken
    elif person:
        email, display, problem = agent.address_for(person, res)  # Contacts, then who has emailed you
        if problem == "cancelled":
            res.message = "Cancelled."
            return True
        if problem == "no email":
            res.message = f"{display} has no email address in Contacts or your Gmail."
        elif problem:
            res.message = f"I couldn't find {person} in Contacts or your Gmail; opened a blank draft."

    context = ""
    subject_hint = ""
    if action == "reply":
        sender = f"from:{email}" if email else (f"from:{person}" if person else "")
        # a topic said after "saying" is the reply text, not a search term
        q = query or (sender + " " + ("" if say or files else topic)).strip()
        r = agent.exec_call(ToolCall("gmail_search", {"query": q or topic}), res)
        rows = (r.output or {}).get("results", []) if r.ok and isinstance(r.output, dict) else []
        if not rows and not query and sender and q != sender:
            r = agent.exec_call(ToolCall("gmail_search", {"query": sender}), res)
            rows = (r.output or {}).get("results", []) if r.ok and isinstance(r.output, dict) else []
        if email and not query:  # never reply on top of somebody else's thread
            rows = [x for x in rows if not x.get("email") or str(x["email"]).lower() == email.lower()]
        if rows:
            first = rows[0]
            subject_hint = first.get("subject", "")
            context = "<data>\n" + json.dumps(rows[:3], ensure_ascii=False)[:1500] + "\n</data>"
            if not email and first.get("email"):
                email = first["email"]
            if not display and first.get("from"):
                display = str(first["from"]).split("<")[0].strip()
        elif query:
            res.message = f"No email matching '{query}', so I opened a blank draft."

    names = [f.rsplit("/", 1)[-1] for f in files]
    if files and not topic:
        if att and not files_skill.SELECTION.fullmatch(att[1]):
            topic = re.sub(r"^(?:the|this|that|all(?: the)?)\s+", "", att[1])
        else:  # "email this to john": name the file, not "this"
            topic = re.sub(r"[-_]+", " ", names[0].rsplit(".", 1)[0]) if len(names) == 1 else f"{len(names)} files"
        say = False
    draft = _draft(agent, display, "" if forced_subject else (topic or subject_hint), context, res, say=say, files=names)
    subject = forced_subject[:1].upper() + forced_subject[1:] if forced_subject else draft["subject"]
    if subject_hint:
        subject = subject_hint if subject_hint.lower().startswith("re:") else "Re: " + subject_hint
    args: Dict[str, Any] = {"to": email, "subject": subject, "body": draft["body"]}
    if files:
        args["attachments"] = files
    r = agent.exec_call(ToolCall("gmail_compose", args), res)
    if r.blocked_reason == "declined by user":
        res.message = "Cancelled."
        return True
    if r.ok:
        res.message = (res.message + " " if res.message else "") + str(r.output)
        note = "" if files else attachment_note(norm)
        if note:
            res.message += " " + note
    elif files:
        res.message = (res.message + " " if res.message else "") + str(r.blocked_reason or r.output)
    return True
