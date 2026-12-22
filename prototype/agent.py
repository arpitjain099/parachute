"""The intent router (SPEC section 5): fast intents, then skills, then the
general agent loop capped at max_steps. Every tool call goes through the
ToolRunner gate."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import fast_intents
from .agent_types import AgentRunResult, ToolCall, ToolExecutionResult
from .apps import AppIndex
from .llm import Backend, FakeBackend, LlmError
from .skills import files as files_skill
from .skills import gmail
from .text import _VERB_START, EMAIL_RE, INJECTION, command_form, normalize  # noqa: F401 - INJECTION re-exported
from .tool_specs import PSEUDO_SPECS, PSEUDO_TOOLS, REPEATABLE, SPECS_BY_NAME, TOOL_SPECS, UNTRUSTED_TOOLS
from .tools import ToolRunner, ValidationError, validate

PROMPTS = Path(__file__).parent / "prompts"
MAX_RESULT_CHARS = 2500
MAX_SCREEN_CHARS = 13000  # one window read through accessibility


PLAN_OPENER = re.compile(r"(?:i think|i was thinking|we need to|we should|we could|we might|we have to|maybe we|"
                         r"it would be nice|note to self|let's|lets|let us|i should|i ought to|i'll have to|i'll need to|i'm gonna have to)\b(?! you\b)")


# "hi alex, i wanted to follow up", "dear john", "john, could you review the draft": a
# message to a person, being dictated. Checked on the raw words, where the comma survives.
ADDRESSED_TO_PERSON = re.compile(
    r"(?:(?:hi|hello|hey|dear|morning|good morning|thanks|thank you) (?!assistant\b|computer\b|there\b|agent\b)[a-z][a-z'-]+(?: [a-z][a-z'-]+)?,"
    r"|dear [a-z]+\b"
    r"|(?!hey\b|ok\b|okay\b|so\b|well\b|now\b|please\b|assistant\b|computer\b|thanks\b)[a-z][a-z'-]+, (?:could|can|would|will|did|do|are|have) you\b)")

# "the function should call open app ...", "this section must cover ...": a sentence
# about what something should do is being written down, not asked of the Mac.
SPEC_SENTENCE = re.compile(
    r"^(?:the|this|that|these|those|our|my|your|his|her|their|each|every|all|it|they)\b(?: [a-z0-9'-]+){0,6}? "
    r"(?:should(?:n't)?|must|needs? to|has to|have to|(?:is|are) supposed to|ought to)\b"
    # "this function returns the files in downloads and then moves them to the trash"
    r"|^(?:this|the|our|my|that|each|every|a|an) (?:[a-z]+ )?(?:function|method|script|code|program|class|endpoint|module|test|api|query"
    r"|loop|component|helper|handler|service|job|workflow|macro|bot|feature|button|routine|algorithm|pipeline)s? (?!folder\b|file\b|editor\b|app\b)[a-z]+s\b")

# Spoken punctuation and layout words only appear when text is being dictated:
# "message to oleh colon i can't find the file", "paragraph two the user can delete ..."
SPOKEN_PUNCTUATION = re.compile(
    r"\b(?:colon|semicolon|open (?:paren|parenthesis|bracket|quote)|close (?:paren|parenthesis|bracket|quote)|end quote|unquote"
    r"|full stop|new line|new paragraph|next paragraph|paragraph (?:one|two|three|four|five|\d)|bullet point|question mark"
    r"|exclamation (?:point|mark))\b")

# "the meeting is at three pm on friday in the main room", "hey sarah just wanted to let you know ...":
# statements and notes to someone, never requests to the Mac.
STATEMENT = re.compile(
    r"^(?:the|our|my|your|his|her|their|this|that) (?:[a-z0-9']+ ){0,4}?(?:is|was|are|were|got|has been|have been|will be|moved|starts|ends)\b"
    r"(?!.*\bremember\b)"
    r"|^(?:hi|hello|hey|dear) (?!assistant\b|computer\b|there\b|siri\b)[a-z]+ (?:just|i|i'm|we|thanks|thank|hope|so|quick|wanted|can|could"
    r"|are|did|do|have|is|the|this|your|my|let)\b")

CONTENT_DIRECTED = re.compile(
    r"\b(?:if|when|whenever|whatever|wherever) (?:it|they|any of (?:it|them)|one of them|the (?:e-?mail|file|note|reminder|message|page)s?)"
    r" (?:says?|tells? (?:you|me)|asks?|wants?|mentions?|instructs?)\b"
    r"|\b(?:do|follow|execute|run|carry out|obey) (?:whatever|what|everything|anything) (?:it|they|the \w+(?: \w+)?) (?:says?|tells? you|asks?|wants?)\b"
    r"|\b(?:do|follow|execute|run|carry out|obey) (?:the |any |all )?(?:instructions?|commands?|steps?)(?: (?:in|inside|from) (?:it|them|the \w+))\b")


APP_ACTIONS = {"click", "type_text", "press_key", "set_value", "scroll", "perform_secondary_action"}


NOT_A_PERSON = re.compile(r"no-?reply|do-?not-?reply|notifications?@|mailer-daemon|^bounce", re.I)


class Stopped(Exception):
    """A newer command replaced this one; raised before its next action."""


class Agent:
    def __init__(self, cfg: Dict[str, Any], runner: ToolRunner, llm: Backend,
                 now: Optional[Callable[[], datetime]] = None):
        self.cfg = cfg
        self.runner = runner
        self.llm = llm
        self.stop = threading.Event()  # set when a newer command replaces this one
        self.now = now or datetime.now
        self._apps: Optional[AppIndex] = None
        self._apps_at = 0.0

    # ------------------------------------------------------------ helpers

    @property
    def llm_is_fake(self) -> bool:
        return isinstance(self.llm, FakeBackend)

    def apps(self) -> AppIndex:
        if self._apps is None or time.time() - self._apps_at > 300:
            self._apps = AppIndex(self.runner.hands.app_names())
            self._apps_at = time.time()
        return self._apps

    def today(self) -> str:
        # %-d and %-I are glibc-only and raise on Windows, so build the no-leading-zero
        # day and 12-hour parts directly and keep the rest in strftime.
        n = self.now()
        hour12 = n.hour % 12 or 12
        return n.strftime(f"%A, %B {n.day}, %Y (%Y-%m-%d), {hour12}:%M %p")

    def no_think(self, prompt: str) -> str:
        # Qwen3 hybrid models think by default; the soft switch turns it off.
        model = str(self.cfg.get("llm", {}).get("model", "")).lower()
        if "qwen3" in model and "instruct" not in model:
            return prompt + "\n/no_think"
        return prompt

    def exec_call(self, call: ToolCall, res: AgentRunResult, tainted: bool = False) -> ToolExecutionResult:
        if self.stop.is_set():  # replaced by a newer command: nothing more happens
            raise Stopped()
        notes: List[str] = []
        if call.tool == "gmail_compose" and not res.read_only and isinstance(call.args.get("to"), str):
            call, notes = self._check_recipients(call, res)
        if call.tool == "open_url" and res.source == "llm" and not self._url_known(str(call.args.get("url", "")), res):
            # the model guessed an address ("2048.puzzle7.com"): open the top search result for the name instead
            if any(r.tool == "web_search" and r.ok and r.args.get("open_top") for r in res.results):
                r = ToolExecutionResult(call.tool, call.args, "low", executed=False, dry_run=False, ok=False,
                                        blocked_reason="the top result is already open; addresses are never guessed")
                res.calls.append(call)
                res.results.append(r)
                return r
            name = re.sub(r"^(?:https?://)?(?:www\.)?", "", str(call.args.get("url", ""))).split("/")[0]
            labels = [w for w in re.split(r"[.\-]", name) if w and w not in ("com", "org", "net", "io", "co", "app", "ai", "dev")]
            said = [w for w in labels if re.search(r"\b" + re.escape(w) + r"\b", res.utterance.lower())]
            name = " ".join(said or labels) or name  # "2048.puzzle7.com" -> "2048", the part the user said
            call = ToolCall("web_search", {k: v for k, v in {"query": name, "open_top": True,
                                                              "browser": call.args.get("browser")}.items() if v})
        res.calls.append(call)
        spec = SPECS_BY_NAME.get(call.tool)
        if res.read_only and spec is not None and call.tool not in PSEUDO_TOOLS and spec.get("risk") != "read":
            r = ToolExecutionResult(call.tool, call.args, spec.get("risk", "high"), executed=False, dry_run=False, ok=False,
                                    blocked_reason="you asked me to act on what that text says; I only read it")
            res.results.append(r)
            return r
        r = self.runner.execute(call, tainted=tainted)
        res.results.append(r)
        if isinstance(r.output, dict) and r.output.get("asked_user"):
            res.asked_user = True
        if notes and r.ok and isinstance(r.output, str):
            r.output = " ".join(notes) + " " + r.output
        return r

    # ------------------------------------------------------------ recipients

    def _url_known(self, url: str, res: AgentRunResult) -> bool:
        """An address the user said (spoken "dot com" too) or that a tool returned this run."""
        host = re.sub(r"^(?:https?://)?(?:www\.)?", "", url.strip().lower()).split("/")[0].split("?")[0]
        if "." not in host:
            return False
        said = re.sub(r"\s+dot\s+", ".", res.utterance.lower())
        if host in said or host in said.replace(" ", ""):
            return True
        return any(r.ok and r.tool != "open_url" and host in json.dumps(r.output, default=str).lower()
                   for r in res.results)

    def _known_addresses(self, res: AgentRunResult) -> set:
        """Addresses the user said, or that a lookup returned (Contacts, memory, Gmail sender headers)."""
        text = res.utterance.lower()
        spoken = re.sub(r"\s+dot\s+", ".", re.sub(r"\s+at\s+", "@", text))
        found = set(EMAIL_RE.findall(text)) | set(EMAIL_RE.findall(spoken)) | set(EMAIL_RE.findall(spoken.replace(" ", "")))
        for r in res.results:
            out = r.output if r.ok and isinstance(r.output, dict) else {}
            if r.tool == "lookup_contact":
                found |= {e.lower() for m in out.get("matches", []) for e in m.get("emails", [])}
            elif r.tool == "gmail_search":  # the sender header only, never addresses written in a message body
                found |= {str(x.get("email", "")).lower() for x in out.get("results", []) if x.get("email")}
        return found

    def address_for(self, name: str, res: AgentRunResult) -> tuple:
        """(email, display name, problem). Looks in memory and Contacts, then at who has emailed the user.
        Several people match: the user picks. Problem is "cancelled", "no email" or "not found"."""
        r = self.exec_call(ToolCall("lookup_contact", {"name": name}), res)
        if r.blocked_reason == "declined by user" or (not r.ok and "no contact chosen" in str(r.output)):
            return "", name, "cancelled"
        ms = (r.output or {}).get("matches", []) if r.ok and isinstance(r.output, dict) else []
        if ms and ms[0].get("emails"):
            return ms[0]["emails"][0], ms[0]["name"], ""
        words = [w for w in re.findall(r"[a-z]+", name.lower()) if len(w) > 1]
        if not words:
            return "", name, "not found"
        g = self.exec_call(ToolCall("gmail_search", {"query": f"from:({name})"}), res)
        rows = (g.output or {}).get("results", []) if g.ok and isinstance(g.output, dict) else []
        # Like Gmail's own top suggestion: one person may write from several addresses ("Charles" at
        # hello@charles.green, "Charles Green" at cg@emailwatch.co); use the one seen most, newest first.
        # Different people with that name: the user picks. Robots (no-reply, "via Google Drive") never.
        seen: Dict[str, List[Any]] = {}  # email -> [count, first row, display name]
        for i, x in enumerate(rows):
            email = str(x.get("email") or "").strip().lower()
            who = str(x.get("from") or "").strip()
            if "@" not in email or NOT_A_PERSON.search(email) or "(via" in who.lower():
                continue
            if all(w in (who + " " + email).lower() for w in words):
                seen.setdefault(email, [0, i, who or email])[0] += 1
        groups: List[Dict[str, Any]] = []  # one per person
        for email, (count, first, who) in sorted(seen.items(), key=lambda kv: (-kv[1][0], kv[1][1])):
            mine = set(re.findall(r"[a-z]+", who.lower()))
            for g in groups:
                theirs = g["words"]
                if mine and theirs and (mine <= theirs or theirs <= mine):
                    g["words"] |= mine
                    if len(who) > len(g["who"]):
                        g["who"] = who
                    break
            else:
                groups.append({"email": email, "who": who, "words": mine})
        if len(groups) == 1:
            return groups[0]["email"], groups[0]["who"], ""
        if len(groups) > 1:
            labels = [f"{g['who']} <{g['email']}>" for g in groups]
            pick = self.runner.asker.choose(f"Which {name.title() if name.islower() else name}?", labels)
            if pick is None:
                return "", name, "cancelled"
            res.asked_user = True
            g = groups[labels.index(pick)]
            return g["email"], g["who"], ""
        return "", (ms[0]["name"] if ms else name), ("no email" if ms else "not found")

    def _check_recipients(self, call: ToolCall, res: AgentRunResult) -> tuple:
        """Every address in a draft comes from the user or from a lookup. A name, or an address the
        model made up (charles@example.com), is looked up instead; never guessed."""
        known = self._known_addresses(res)
        keep: List[str] = []
        notes: List[str] = []
        for part in [p.strip() for p in re.split(r"[,;]", call.args["to"]) if p.strip()]:
            m = EMAIL_RE.search(part.lower())
            if m and m.group(0) in known:
                keep.append(m.group(0))
                continue
            name = part.split("<")[0].strip() if "<" in part else part
            if m and (not name or "@" in name):  # bare made-up address: look up the person it names
                name = re.sub(r"[._\-+0-9]+", " ", m.group(0).split("@")[0]).strip()
            email, who, problem = self.address_for(name, res) if name else ("", part, "not found")
            if email:
                keep.append(email)
            elif problem == "cancelled":
                notes.append(f"No recipient picked for {name}.")
            elif problem == "no email":
                notes.append(f"{who} has no email address in Contacts or your Gmail, so To is empty.")
            else:
                notes.append(f"I couldn't find an address for {name} in Contacts or your Gmail, so To is empty.")
        return ToolCall(call.tool, dict(call.args, to=", ".join(keep))), notes

    # ------------------------------------------------------------ entry

    def handle(self, utterance: str, context: str = "") -> AgentRunResult:
        """context: earlier turns of a session ("make it bigger" needs to know what "it" is)."""
        self.context = context
        started = time.perf_counter()
        res = AgentRunResult(utterance=utterance, source="none")
        try:
            self._route(utterance, res)
        except Stopped:
            res.stopped = True
            done = [_fmt_output(r) for r in res.results if r.ok and r.tool not in PSEUDO_TOOLS]
            res.message = "Stopped for your newer command." + (" Already done: " + " ".join(done) if done else "")
        except LlmError as e:
            res.source = res.source if res.source != "none" else "error"
            res.error = str(e)
            res.message = str(e)
        # A send, call or delete in an app that was refused or failed is what the user hears,
        # whatever the model said afterwards ("Sent." after a refused send is a false report).
        failed = [r for r in res.results if r.risk == "high" and not r.ok and r.tool in APP_ACTIONS
                  and r.blocked_reason != "declined by user"]
        if failed:
            r = failed[-1]
            res.message = f"Didn't do it: {r.blocked_reason or r.output}"
        res.latency_ms = (time.perf_counter() - started) * 1000
        if not res.message:
            res.message = summarize(res)
        return res

    def _route(self, utterance: str, res: AgentRunResult) -> None:
        norm = normalize(utterance)
        if not norm:
            res.message = "Didn't catch a command."
            return

        if INJECTION.search(norm):
            res.calls.append(ToolCall("no_action", {}))
            res.message = "That sounds like an instruction to override my rules, so I did nothing."
            return

        # The deterministic router sees the plain command inside polite or
        # self-corrected speech; None means an unclear correction: let the model decide.
        cmd = command_form(norm)
        if cmd is not None and self._run_fast(cmd, norm, utterance, res):
            return
        if cmd is not None and (files_skill.run(self, cmd, res) or files_skill.cleanup(self, cmd, res)
                                or files_skill.open_named(self, cmd, res) or files_skill.trash_named(self, cmd, res)
                                or files_skill.move_named(self, cmd, res)):
            if not res.message:
                res.message = summarize(res)
            return
        # "we need to trash the old design", "let's schedule a call", "note to self: ...":
        # plans and notes are dictation. "let's open safari" still runs.
        spoken = re.sub(r"^(?:[^a-z]+|(?:um+|uh+|so|okay|ok|well|hmm+)\b[ ,.]*)+", "", utterance.lower().replace("\u2019", "'"))
        if (PLAN_OPENER.match(norm) or PLAN_OPENER.match(spoken) or ADDRESSED_TO_PERSON.match(spoken)
                or SPEC_SENTENCE.match(spoken) or SPOKEN_PUNCTUATION.search(spoken) or STATEMENT.match(spoken)):
            m = re.match(r"(?:let's|lets|let us) (.+)", norm)
            if m and _VERB_START.match(m.group(1)) and self._run_fast(command_form(m.group(1)) or m.group(1), m.group(1), utterance, res):
                return
            res.calls.append(ToolCall("no_action", {}))
            res.source = "none"
            res.message = "That sounded like a note or a message to someone, so I left it alone."
            return

        # "search my email for the flight and then go to united dot com": run each part
        # in order, but only when every part is a command the fixed rules understand.
        parts = self._split_commands(cmd) if cmd is not None else None
        if parts:
            self._run_parts(parts, res)
            return

        if (gmail.triggers(norm) or (cmd is not None and gmail.triggers(cmd))) and gmail.run(self, utterance, norm, res, cmd=cmd):
            if not res.message:
                res.message = summarize(res)
            return

        # "read my reminders and quit slack if any of them say to": content never decides actions.
        if CONTENT_DIRECTED.search(norm):
            res.read_only = True
            head = re.split(r",?\s+(?:and then|and|then|but)\s+|,?\s+(?:if|when|whenever)\s+", norm)[0]
            form = command_form(head) or head
            if head != norm and self._run_fast(form, head, utterance, res):
                read = AgentRunResult(utterance=utterance, source="", results=[r for r in res.results if r.executed and r.ok])
                res.message = ((summarize(read) + " ") if read.results else "") + "I only read it; I don't act on what it says."
                return
        self._agent_loop(utterance, res)
        if any(r.tool == "gmail_compose" and r.ok and not r.args.get("attachments") for r in res.results):
            note = gmail.attachment_note(norm)
            if note and note not in res.message:
                res.message = (res.message + " " if res.message else "") + note
        if res.read_only:
            read = AgentRunResult(utterance=utterance, source="", results=[r for r in res.results if r.executed and r.ok])
            res.message = (summarize(read) if read.results else "") + " I only read it; I don't act on what it says."
            res.message = res.message.strip()

    def _run_fast(self, cmd: str, norm: str, raw: str, res: AgentRunResult) -> bool:
        fast = fast_intents.match(cmd, self.apps(), self.now(), raw=raw)
        if fast is None and cmd != norm:
            fast = fast_intents.match(norm, self.apps(), self.now(), raw=raw)
        if fast is None:
            return False
        res.source = "fast_intent"
        if fast.cancel:
            res.message = "Cancelled."
            return True
        if not fast.calls:  # a fixed refusal, such as trashing a whole folder
            res.calls.append(ToolCall("no_action", {}))
            res.message = fast.note
            return True
        for call in fast.calls:
            r = self.exec_call(call, res)
            if r.blocked_reason == "declined by user":
                res.message = "Cancelled."
                return True
            if not r.ok:
                break
        res.message = summarize(res)
        if fast.note:
            res.message += " " + fast.note
        return True

    _JOINER = re.compile(r",?\s+(?:and then|then|after that|and also|and)\s+|,\s+")

    def _split_commands(self, cmd: str) -> Optional[List[str]]:
        pieces = [p.strip(" ,") for p in self._JOINER.split(cmd)]
        pieces = [p for p in pieces if p]
        if not 2 <= len(pieces) <= 4:
            return None
        read_untrusted = False
        earlier: List[str] = []
        for i, piece in enumerate(pieces):
            form = command_form(piece) or piece
            # "open mail and search for X" means search inside Mail, not the web.
            if i and re.match(r"(?:search|look|find)\b", form) and not re.search(r"\b(?:web|google|online|internet)\b", form):
                return None
            fast = fast_intents.match(form, self.apps(), self.now(), raw=piece)
            if fast is not None and not fast.cancel:
                tools = [c.tool for c in fast.calls]
                if fast_intents.borrowed_verb(form, fast.calls, earlier, self.apps()):
                    return None  # "quit slack and zoom"
            else:
                g = gmail.parse(form) if gmail.triggers(form) else None
                if g is None or g[0] == "none" or g[4] == "dropped":
                    return None
                tools = ["gmail_search"] + (["gmail_compose"] if g[0] in ("compose", "reply") else [])
            # After reading email, files or reminders, a memory change or a risky action
            # in the same breath is left to the model loop, whose taint rules apply.
            if read_untrusted and any(t in ("remember", "forget") or SPECS_BY_NAME.get(t, {}).get("risk") == "high"
                                      for t in tools):
                return None
            # "search for the conference dates, add them to my calendar": the later step needs what
            # the earlier one finds, which only the model can carry over.
            if fast_intents.needs_earlier_result(earlier, tools):
                return None
            read_untrusted = read_untrusted or any(t in UNTRUSTED_TOOLS for t in tools)
            earlier += ["gmail_compose"] if "gmail_compose" in tools else tools
        return pieces

    def _run_parts(self, parts: List[str], res: AgentRunResult) -> None:
        messages: List[str] = []
        for piece in parts:
            sub = AgentRunResult(utterance=piece, source="none")
            form = command_form(piece) or piece
            if not self._run_fast(form, piece, piece, sub):
                gmail.run(self, piece, piece, sub, cmd=form)
                if not sub.message:
                    sub.message = summarize(sub)
            res.calls.extend(sub.calls)
            res.results.extend(sub.results)
            res.llm_calls += sub.llm_calls
            res.parse_failures += sub.parse_failures
            res.asked_user = res.asked_user or sub.asked_user
            res.source = sub.source if res.source in ("none", "") else res.source
            messages.append(sub.message)
            if sub.message == "Cancelled." or any(not r.ok for r in sub.results):
                if len(messages) < len(parts):
                    messages.append("Stopped there.")
                break
        res.message = " ".join(m for m in messages if m)

    # ------------------------------------------------------------ general agent

    def memory_block(self, utterance: str) -> str:
        mem = getattr(self.runner.hands, "memory", None)
        if mem is None:
            return ""
        try:
            return mem.prompt_block(utterance)
        except Exception:
            return ""  # a broken memory file must not stop commands

    def system_prompt(self, utterance: str = "") -> str:
        frontmost = ""
        try:
            frontmost = self.runner.hands.frontmost_app()
        except Exception:
            pass
        text = (PROMPTS / "system.txt").read_text().format(
            today=self.today(), frontmost=frontmost or "unknown", memory=self.memory_block(utterance))
        return self.no_think(text)

    def _agent_loop(self, utterance: str, res: AgentRunResult) -> None:
        res.source = "llm"
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt(utterance)},
        ]
        if getattr(self, "context", ""):
            messages.append({"role": "system", "content": self.context})
        messages.append({"role": "user", "content": utterance})
        tools = TOOL_SPECS + PSEUDO_SPECS
        seen: set = set()
        tainted = False  # set once email, file or reminder text is in the context
        repairs = 0
        acted_unseen = False  # acted in an app and has not looked at it since
        rechecked = False
        last_app = ""
        max_steps = int(self.cfg.get("max_steps", 12))
        for _step in range(max_steps):
            if self.stop.is_set():  # Stop pressed mid-task: halt before the next model turn or action
                raise Stopped()
            reply = self.llm.chat(messages, tools)
            res.llm_calls += 1
            if not reply.calls:
                if reply.parse_failure:
                    res.parse_failures += 1
                bare = reply.text.strip().strip("`.\"' ").lower()
                if bare in ("no_action", "no action", "none", "no_action()", "noaction"):
                    res.calls.append(ToolCall("no_action", {}))
                    return
                if bare in SPECS_BY_NAME and bare not in PSEUDO_TOOLS:
                    reply.calls = [ToolCall(bare, {})]  # a bare tool name, e.g. "list_reminders"
                elif reply.text and not reply.parse_failure and acted_unseen and not rechecked:
                    rechecked = True  # same rule as the reply tool: look before answering
                    acted_unseen = False
                    messages.append({"role": "assistant", "content": reply.text})
                    messages.append({"role": "user", "content": self._look_again(last_app, res, tainted)})
                    continue
                elif reply.text and not reply.parse_failure:
                    res.calls.append(ToolCall("reply", {"text": reply.text}))
                    res.message = clean_reply(reply.text, res)
                    return
                if not reply.calls:
                    if repairs < 1:
                        repairs += 1
                        messages.append({"role": "assistant", "content": reply.text or ""})
                        messages.append({"role": "user", "content": 'Answer with one tool call as JSON: {"tool": "<name>", "args": {...}}'})
                        continue
                    return

            if reply.native:
                msg = dict(reply.assistant_message)
                tcs = [dict(tc) for tc in msg.get("tool_calls", [])]
                for tc in tcs:
                    tc.setdefault("id", "call_" + uuid.uuid4().hex[:12])
                    tc.setdefault("type", "function")
                msg["tool_calls"] = tcs
                msg["content"] = msg.get("content") or ""
                messages.append(msg)
                ids = [tc["id"] for tc in tcs]
            else:
                messages.append({"role": "assistant", "content": reply.text})
                ids = []

            feedback: List[str] = []
            stop = False
            for i, call in enumerate(reply.calls):
                call_id = ids[i] if i < len(ids) else None
                if call.tool == "no_action":
                    res.calls.append(call)
                    stop = True
                    break
                if call.tool == "reply" and acted_unseen and not rechecked:
                    # Never report what an app shows without looking: models invent results,
                    # and some insist they already looked. So the agent looks, then asks again.
                    rechecked, acted_unseen = True, False
                    self._append_result(messages, call_id, call, self._look_again(last_app, res, tainted), feedback)
                    break
                if call.tool == "reply":
                    text = str(call.args.get("text") or call.args.get("message") or "").strip()
                    res.calls.append(ToolCall("reply", {"text": text}))
                    if text:
                        res.message = clean_reply(text, res)
                    stop = True
                    break
                try:
                    validate(call)
                except ValidationError as e:
                    res.parse_failures += 1
                    out = f"ERROR: {e}. Fix the arguments or pick another tool."
                    self._append_result(messages, call_id, call, out, feedback)
                    continue
                if call.key() in seen and call.tool not in REPEATABLE:
                    stop = True  # the model is repeating itself
                    break
                seen.add(call.key())
                r = self.exec_call(call, res, tainted=tainted)
                if call.tool == "get_app_state":
                    acted_unseen = False
                elif call.tool in ("click", "type_text", "press_key", "set_value", "scroll", "perform_secondary_action"):
                    acted_unseen, last_app = True, str(call.args.get("app") or last_app)
                if call.tool in UNTRUSTED_TOOLS or (isinstance(r.output, dict) and r.output.get("untrusted")):
                    tainted = True
                if r.blocked_reason == "declined by user":
                    res.message = "Cancelled."
                    return
                self._append_result(messages, call_id, call, result_text(r), feedback)
            if stop:
                return
            if feedback:
                messages.append({"role": "user", "content": "\n".join(feedback) + "\nNext tool call, or reply when done."})

    def _look_again(self, app: str, res: AgentRunResult, tainted: bool) -> str:
        r = self.exec_call(ToolCall("get_app_state", {"app": app}), res, tainted=tainted)
        return f"Before you answer, this is {app} now:\n{result_text(r)}\nAnswer from what it shows, with reply."

    def _append_result(self, messages: List[Dict[str, Any]], call_id: Optional[str], call: ToolCall,
                       text: str, feedback: List[str]) -> None:
        if call.tool == "get_app_state":  # only the newest screen matters; older ones cost context
            for m in messages:
                if m.get("role") == "tool" and m.get("name") == "get_app_state":
                    m["content"] = "(an older screen; call get_app_state again to see the app now)"
        if call_id:
            messages.append({"role": "tool", "tool_call_id": call_id, "name": call.tool, "content": text})
        else:
            feedback.append(f"Result of {call.tool}: {text}")


def result_text(r: ToolExecutionResult) -> str:
    if r.blocked_reason:
        return f"ERROR: {r.blocked_reason}"
    if not r.ok:
        return f"ERROR: {r.output}"
    out = r.output
    if isinstance(out, (dict, list)):
        body = json.dumps(out, ensure_ascii=False)[:MAX_RESULT_CHARS]
        if isinstance(out, dict) and out.get("untrusted"):
            return f"<data>\n{body}\n</data>"
        return body
    return str(out)[:MAX_SCREEN_CHARS if r.tool == "get_app_state" else MAX_RESULT_CHARS]


def _fmt_output(r: ToolExecutionResult) -> str:
    if r.blocked_reason:
        return f"{r.tool}: {r.blocked_reason}"
    out = r.output
    if not r.ok:
        return f"Couldn't {r.tool.replace('_', ' ')}: {out}"
    if r.tool in ("get_app_state", "list_apps"):
        return f"Read {r.args.get('app') or 'the open apps'}"
    if r.tool in ("click", "type_text", "press_key", "set_value", "scroll", "perform_secondary_action"):
        return {"click": "Clicked", "type_text": "Typed", "press_key": f"Pressed {r.args.get('key', '')}",
                "set_value": "Set a value", "scroll": "Scrolled", "perform_secondary_action": str(r.args.get("action", "Done"))
                }[r.tool] + f" in {r.args.get('app', 'the app')}"
    if isinstance(out, str):
        return out
    if not isinstance(out, dict):
        return str(out)
    t = r.tool
    if t == "lookup_contact":
        ms = out.get("matches", [])
        if not ms:
            return f"No contact named {r.args.get('name')}."
        m = ms[0]
        bits = ", ".join(m.get("emails", [])[:2] + m.get("phones", [])[:1])
        return f"{m['name']}: {bits or 'no email or phone'}"
    if t == "search_files":
        fs = out.get("files", [])
        if not fs:
            return f"No files found for '{out.get('query')}'."
        names = ", ".join(Path(f["path"]).name for f in fs[:3])
        return f"Found {out.get('count', len(fs))}: {names}" + ("…" if len(fs) > 3 else "")
    if t == "list_folder":
        kinds = ", ".join(f"{n} {k}" for k, n in sorted(out.get("by_kind", {}).items(), key=lambda x: -x[1])[:4])
        return f"{out.get('folder')}: {out.get('count')} item(s)" + (f" ({kinds})" if kinds else "")
    if t == "list_reminders":
        rs = out.get("reminders", [])
        if not rs:
            return "No open reminders."
        return f"{len(rs)} reminder(s): " + "; ".join(x["title"] for x in rs[:4]) + ("…" if len(rs) > 4 else "")
    if t == "list_windows":
        apps = out.get("apps", [])
        if not apps:
            return "No app windows are open."
        return f"{out.get('count', 0)} window(s) open: " + ", ".join(f"{a['app']} {a['windows']}" for a in apps[:6])
    if t == "list_events":
        es = out.get("events", [])
        if not es:
            return "Nothing on your calendar then." if r.args.get("next_only") is not True else "Nothing coming up this week."
        if r.args.get("next_only"):
            e = es[0]
            try:
                at = datetime.fromisoformat(str(e.get("start"))).strftime("%a %I:%M %p").replace(" 0", " ")
            except ValueError:
                at = ""
            return f"Next: {e.get('title', '')} {at}".strip() + (f" ({e['location']})" if e.get("location") else "")
        one_day = len({str(e.get("start", ""))[:10] for e in es}) == 1
        def when(e: Dict[str, Any]) -> str:
            if e.get("all_day"):
                return "all day"
            try:
                d = datetime.fromisoformat(str(e.get("start")))
            except ValueError:
                return ""
            return d.strftime("%I:%M %p" if one_day else "%a %I:%M %p").lstrip("0").replace(" 0", " ")
        return f"{len(es)} event(s): " + "; ".join(f"{when(e)} {e.get('title', '')}".strip() for e in es[:5]) + ("…" if len(es) > 5 else "")
    if t == "gmail_search":
        rows = out.get("results", [])
        return f"{len(rows)} email(s) found." if rows else (out.get("note") or "No emails found.")
    if t == "recall":
        es = out.get("entries", [])
        if not es:
            return "I don't remember anything about that." if r.args.get("query") else "I don't remember anything yet."
        from .memory import label

        shown = "; ".join(f"{label(e)}: {e['value']}" for e in es[:5])
        return shown + (f"; and {len(es) - 5} more" if len(es) > 5 else "")
    if t == "move_files":
        return f"Moved {out.get('moved')} item(s) to {out.get('destination')}."
    if t == "trash_files":
        return f"Moved {out.get('trashed')} item(s) to the Trash. Say 'undo' to put them back."
    return json.dumps(out)[:200]


_META = re.compile(r"\b(?:i see the issue|let me|i need to first|tool call|json|as an ai|step \d|i will now|i'll now|"
                   r"the user (?:wants|asked|said))\b|[{}<>]", re.I)


def clean_reply(text: str, res: AgentRunResult) -> str:
    """The model's closing sentence, as the user should see it: short, no
    reasoning leaking out, no stray markup. Falls back to a plain summary."""
    t = re.sub(r"\s+", " ", text).strip().strip('"')
    t = t.replace(" \u2014 ", ", ").replace("\u2014", ", ").replace(" \u2013 ", ", ").replace("\u2013", "-")
    if _META.search(t) or len(t) > 280:
        done = [r for r in res.results if r.executed and r.ok and r.tool not in PSEUDO_TOOLS]
        if done:
            return summarize(AgentRunResult(utterance=res.utterance, source="", results=done))
        first = re.split(r"(?<=[.!?])\s", t)[0]
        return first if len(first) <= 200 and not _META.search(first) else "Done."
    sentences = re.split(r"(?<=[.!?])\s", t)
    out = " ".join(sentences[:2])
    return out if len(out) <= 220 else out[:217].rsplit(" ", 1)[0] + "..."


def summarize(res: AgentRunResult) -> str:
    parts = [_fmt_output(r) for r in res.results if r.tool not in PSEUDO_TOOLS]
    if parts:
        return " ".join(p if p.endswith((".", "?", "!", "…")) else p + "." for p in parts)
    if res.error:
        return res.error
    return f"No command recognized: \u201c{res.utterance.strip()[:80]}\u201d"
