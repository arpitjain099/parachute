"""Local server that Handy's post-processing calls (SPEC Phase 0).

Handy sends the transcript as an OpenAI chat completion. The server answers
at once with HANDY_MARKER (the transcription hook turns that into "paste
nothing") and runs the command on a single worker thread, so a confirmation
dialog never runs into Handy's 60 s post-processing timeout.

Security: binds to 127.0.0.1 only and rejects browser requests (any Origin
header, a non-JSON content type, or a Host other than localhost), so a web
page cannot drive the agent through DNS rebinding or a simple form POST.
"""
from __future__ import annotations

import json
import queue
import re
import shutil
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from . import config as config_mod
from . import osa, platform_api
from .agent_types import AgentRunResult
from .config import HANDY_MARKER, LOG_DIR
from .live import LiveState
from .text import CANCEL_PHRASES

APP_VERSION = "0.1.2"  # kept in step with app/src-tauri/tauri.conf.json
RELEASES_REPO = "arpitjain099/parachute"
_update_cache: Dict[str, Any] = {"at": 0.0, "data": None}


def _ver_tuple(s: str):
    nums = [int(x) for x in re.findall(r"\d+", s)[:3]]
    return tuple(nums) if nums else (0,)


def check_update(timeout: float = 4.0, force: bool = False) -> Dict[str, Any]:
    """Ask GitHub for the newest release and compare it to this build. Cached for an hour,
    unless force is set (a user pressing "check for updates" wants a fresh answer).
    Offline (the normal case for this app), it just reports the current version, no error."""
    now = time.time()
    cached = _update_cache.get("data")
    if not force and cached is not None and now - float(_update_cache.get("at", 0)) < 3600:
        return cached
    data = {"version": APP_VERSION, "latest": "", "update_available": False, "checked": False,
            "url": f"https://github.com/{RELEASES_REPO}/releases"}
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{RELEASES_REPO}/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "parachute-updater"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode())
        tag = str(j.get("tag_name") or "").lstrip("vV")
        data["latest"] = tag
        data["url"] = j.get("html_url") or data["url"]
        data["update_available"] = bool(tag) and _ver_tuple(tag) > _ver_tuple(APP_VERSION)
        data["checked"] = True
    except urllib.error.HTTPError as e:
        # 404 means we reached GitHub and there is simply no published release yet
        # (a draft does not count): that is "up to date", not an error.
        if e.code == 404:
            data["checked"] = True
        # Any other HTTP status (rate limit, server error) leaves checked False.
    except Exception:
        pass  # genuinely offline or a timeout: report the current version only
    _update_cache.update(at=now, data=data)
    return data

MODEL_ID = "voice-agent"


def extract_utterance(body: Dict[str, Any]) -> str:
    """The transcript from a chat completion request, tolerant of Handy prompt
    templates other than a bare ${output}."""
    msgs = body.get("messages") or []
    text = ""
    for m in reversed(msgs):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
            text = str(c or "")
            break
    m = re.search(r"<transcript>\s*(.*?)\s*</transcript>", text, re.S)
    if m:
        return m.group(1).strip()
    m = re.search(r"\n(?:Transcript|Text):\s*\n(.*)$", text, re.S)
    if m:
        return m.group(1).strip()
    return text.strip()


def completion(content: str, model: str = MODEL_ID) -> Dict[str, Any]:
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:16],
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


APP_DIR_WEB = Path(__file__).parent / "web" / "app"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                ".gif": "image/gif"}
SETTINGS_PANES = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
    "contacts": "x-apple.systempreferences:com.apple.preference.security?Privacy_Contacts",
    "reminders": "x-apple.systempreferences:com.apple.preference.security?Privacy_Reminders",
    "calendars": "x-apple.systempreferences:com.apple.preference.security?Privacy_Calendars",
    "files": "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders",
    "handy-download": "https://handy.computer",
    "ollama-download": "https://ollama.com/download",
}


class LocalHTTPServer(ThreadingHTTPServer):
    """HTTPServer.server_bind calls socket.getfqdn(), a reverse DNS lookup that
    can go out over multicast DNS. Inside the Mac app that makes macOS ask for
    Local Network access, which this loopback-only server never needs."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


class Job:
    def __init__(self, utterance: str, wait: bool, fn: Any = None, context: str = ""):
        self.utterance = utterance
        self.context = context  # earlier turns of a session, for follow-ups
        self.report = not wait
        self.fn = fn  # a callable runs on the worker instead of the agent (undo from the app)
        self.done = threading.Event() if wait else None
        self.result: Optional[AgentRunResult] = None
        self.value: Any = None


class AgentService:
    def __init__(self, cfg: Dict[str, Any], agent: Any, notify: bool = True, live: Optional[LiveState] = None):
        self.cfg = cfg
        self.agent = agent
        self.live = live or LiveState()
        self.notify_enabled = notify
        self.jobs: "queue.Queue[Job]" = queue.Queue(maxsize=3)
        self.busy = False
        self._recent: Dict[str, float] = {}
        self.dest = config_mod.llm_destination(cfg)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.log_path = LOG_DIR / "agent.jsonl"
        self.session: Any = None  # session mode (prototype/session.py), set by serve()
        self.worker = threading.Thread(target=self._loop, name="agent-worker", daemon=True)
        self.worker.start()
        self._warm()

    def _warm(self) -> None:
        from .llm import ollama_keep_alive

        keep = str(self.cfg.get("llm", {}).get("keep_alive", "10m"))
        threading.Thread(target=ollama_keep_alive, args=(self.cfg, keep), name="warm", daemon=True).start()

    def submit(self, utterance: str, wait: bool = False, interrupt: bool = True, context: str = "",
               force: bool = False) -> Optional[Job]:
        """interrupt: a new command replaces the running one (a deliberate key press). In a session the
        mic also hears asides, so speech waits its turn and only "stop" interrupts.
        force: run even when paused from the menu bar (a typed command is deliberate)."""
        if self.live.paused and not wait and not force:
            return None  # paused from the menu bar: ignore commands, dictation is unaffected
        key = utterance.strip().lower()
        now = time.time()
        if not wait and key and now - self._recent.get(key, 0) < 2.0:
            return None  # duplicate delivery of the same transcript
        self._recent = {k: t for k, t in self._recent.items() if now - t < 10}
        self._recent[key] = now
        stop_words = CANCEL_PHRASES | {"stop it", "stop that", "cancel that"}
        if self.busy and (interrupt or key.strip(" .!?,") in stop_words):  # the newest command wins
            self.stop_current()
            if key.strip(" .!?,") in stop_words:
                return None  # "stop" only stops
        job = Job(utterance, wait or not interrupt, context=context)
        job.report = not wait  # a session's command is still shown/notified like a hotkey one
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            self.notify("Still working on earlier commands. Try again in a moment.", problem=True)
            return None
        return job

    def stop_current(self) -> None:
        """Stop the running command before its next action, close its confirmation, skip queued ones."""
        self.agent.stop.set()
        self.live.cancel_prompt()
        kept = []
        while True:
            try:
                old = self.jobs.get_nowait()
            except queue.Empty:
                break
            if old.fn is not None:
                kept.append(old)  # undo from the app still runs
                continue
            old.result = AgentRunResult(utterance=old.utterance, source="none", stopped=True,
                                        message="Skipped for your newer command.")
            if old.done is not None:
                old.done.set()
        for k in kept:
            self.jobs.put_nowait(k)

    def notify(self, message: str, problem: bool = False) -> None:
        if not self.notify_enabled or self.live.app_present():
            return  # the app's pill shows results itself
        title = "Parachute" + (": problem" if problem else "")
        subtitle = f"Cloud: {self.dest}" if self.dest else ""
        platform_api.notify(message, title, subtitle)

    def run_on_worker(self, fn: Any, timeout: float = 120) -> Any:
        """Run fn on the agent worker, after any queued commands, and wait for it."""
        job = Job("", True, fn)
        self.jobs.put(job, timeout=5)
        if not job.done.wait(timeout):
            raise TimeoutError("timed out")
        if isinstance(job.value, Exception):
            raise job.value
        return job.value

    def _loop(self) -> None:
        while True:
            job = self.jobs.get()
            if job.fn is not None:
                try:
                    job.value = job.fn()
                except Exception as e:
                    job.value = e
                job.done.set()
                continue
            self.agent.stop.clear()
            self.busy = True
            self.live.started(job.utterance, self.dest)
            try:
                res = self.agent.handle(job.utterance, context=job.context)
            except Exception as e:  # keep serving after a bug
                traceback.print_exc()
                res = AgentRunResult(utterance=job.utterance, source="error", error=str(e), message=f"Internal error: {e}")
            finally:
                self.busy = False
            job.result = res
            self._log(res)
            if res.llm_calls:
                self._warm()
            problem = bool(res.error) or any((not r.ok) and r.blocked_reason != "declined by user" for r in res.results)
            self.live.finished(res, problem)
            if job.report:
                self.notify(res.message, problem=problem)
            if job.done is not None:
                job.done.set()
            print(f"[{time.strftime('%H:%M:%S')}] {res.source:<12} {job.utterance!r} -> {res.message}  ({res.latency_ms:.0f} ms)", flush=True)

    def _log(self, res: AgentRunResult) -> None:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": res.source,
                 "tools": [c.tool for c in res.action_calls], "ok": [r.ok for r in res.results],
                 "error": res.error, "latency_ms": round(res.latency_ms)}
        if self.cfg.get("log_transcripts"):
            entry["utterance"] = res.utterance
            entry["calls"] = [{"tool": c.tool, "args": c.args} for c in res.calls]
            entry["message"] = res.message
        try:
            with self.log_path.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            pass


class SettingsAPI:
    """Backs the /settings page: model picker, status, and a dry-run tester."""

    def __init__(self, service: AgentService):
        from .catalog import Downloads

        self.service = service
        self.downloads = Downloads()
        self._tester = None
        service.live.memory_lookup = self._memory_id

    def _memory_id(self, subject: str, key: str) -> Optional[str]:
        from .memory import norm_key, norm_subject

        k = norm_key(key)
        for e in self.memory().list(subject=norm_subject(subject)):
            if e.get("key") == k:
                return e.get("id")
        return None

    # ------------------------------------------------------------ app: onboarding

    def onboarding(self) -> Dict[str, Any]:
        from . import catalog, doctor, handy

        cfg = self.service.cfg
        port = int(cfg["server"]["port"])
        h_installed = handy.installed()
        connected = False
        if h_installed:
            try:
                connected = handy.settings_status(port)[0] and handy.hook_status() == "ok"
            except Exception:
                connected = False
        try:
            models = catalog.listing(cfg)
            ollama_running = True
        except Exception:
            models, ollama_running = [], False
        ollama_installed = bool(shutil.which("ollama")) or Path("/Applications/Ollama.app").exists() or ollama_running
        ram = doctor.ram_gb()
        try:
            rec = catalog.recommended(ram).get("ollama_tag") or ""
        except Exception:
            rec = ""
        return {
            "done": bool(cfg.get("onboarded")), "ram_gb": ram, "recommended": rec,
            "handy": {"installed": h_installed, "running": h_installed and handy.running(),
                      "version": handy.version() if h_installed else "", "connected": connected,
                      "session_key": "option_right" if self.service.session else "",
                      "command_hotkey": handy.command_hotkey() if h_installed else "",
                      "dictation_hotkey": handy.dictation_hotkey() if h_installed else ""},
            "ollama": {"installed": ollama_installed, "running": ollama_running},
            "brain": {"model": cfg["llm"]["model"], "cloud": self.service.dest or ""},
            "models": models, "downloads": self.downloads.state,
        }

    def onboarding_post(self, path: str, body: Dict[str, Any]):
        from . import doctor, handy

        cfg = self.service.cfg
        if path == "/api/onboarding/done":
            cfg["onboarded"] = True
            config_mod.save(cfg)
            return 200, {"ok": True}
        if path == "/api/onboarding/open":
            target = str(body.get("target") or "")
            if target == "handy":
                handy.launch_handy()
                return 200, {"ok": True}
            url = SETTINGS_PANES.get(target)
            if not url:
                return 400, {"error": "unknown target"}
            platform_api.open_url(url)
            return 200, {"ok": True}
        if path == "/api/onboarding/permission":
            # One button, one macOS prompt: only the permission that was clicked is asked for.
            name = body.get("name")
            if name not in doctor.PERMISSIONS:
                return 400, {"error": "unknown permission"}
            ok, detail = doctor.ask_permission(name)
            return 200, {"name": name, "ok": ok, "detail": detail}
        if path == "/api/onboarding/permission-status":
            return 200, {"status": doctor.permission_status()}
        if path == "/api/onboarding/connect-handy":
            if not handy.installed():
                return 409, {"error": "Handy isn't installed yet. Get it from handy.computer, open it once, then try again."}
            try:
                handy.install_hook()
                was_running = handy.running()
                if was_running and not handy.quit_handy():
                    return 409, {"error": "Handy didn't quit. Quit it from its menu bar icon and try again."}
                handy.configure(int(cfg["server"]["port"]))
                handy.launch_handy()
            except Exception as e:
                return 500, {"error": str(e)}
            return 200, {"ok": True, "message": "Connected. Handy restarted."}
        return 404, {"error": "not found"}

    # ------------------------------------------------------------ app: live

    def app_post(self, path: str, body: Dict[str, Any]):
        live = self.service.live
        if path == "/api/ui/answer":
            return (200, {"ok": True}) if live.answer(body) else (409, {"error": "that prompt is gone"})
        if path == "/api/pause":
            if not isinstance(body.get("paused"), bool):
                return 400, {"error": "paused must be true or false"}
            live.set_paused(body["paused"])
            return 200, {"ok": True, "paused": body["paused"]}
        if path == "/api/undo":
            hands = self.service.agent.runner.hands
            try:
                msg = self.service.run_on_worker(hands.undo_last)
            except Exception as e:
                return 409, {"error": str(e) or "Nothing to undo."}
            live.mark_undone()
            return 200, {"ok": True, "message": str(msg)}
        if path == "/api/config":
            cfg = self.service.cfg
            changed = False
            if "log_transcripts" in body:
                if not isinstance(body["log_transcripts"], bool):
                    return 400, {"error": "log_transcripts must be true or false"}
                cfg["log_transcripts"] = body["log_transcripts"]
                changed = True
            if "confirm_timeout_s" in body:
                v = body["confirm_timeout_s"]
                if not isinstance(v, int) or isinstance(v, bool) or not 15 <= v <= 300:
                    return 400, {"error": "confirm_timeout_s must be 15 to 300"}
                cfg["confirm_timeout_s"] = v
                changed = True
            if "email_client" in body:
                if body["email_client"] not in ("gmail", "mail"):
                    return 400, {"error": "email_client must be gmail or mail"}
                cfg["email_client"] = body["email_client"]
                changed = True
            if "show_only" in body:
                if not isinstance(body["show_only"], bool):
                    return 400, {"error": "show_only must be true or false"}
                cfg["show_only"] = body["show_only"]
                runner = getattr(self.service.agent, "runner", None)
                if runner is not None:  # take effect now, without a rebuild
                    runner.show_only = body["show_only"]
                changed = True
            if not changed:
                return 400, {"error": "nothing to change"}
            config_mod.save(cfg)
            return 200, {"ok": True}
        return 404, {"error": "not found"}

    def state(self) -> Dict[str, Any]:
        from . import catalog, doctor, handy

        cfg = self.service.cfg
        try:
            models = catalog.listing(cfg)
            ollama = True
        except Exception:
            models, ollama = [], False
        checks = [{"status": st, "name": n, "detail": d, "fix": f} for st, n, d, f in doctor.run_checks(cfg)]
        return {
            "ram_gb": doctor.ram_gb(), "ollama": ollama, "models": models, "downloads": self.downloads.state,
            "brain": {"model": cfg["llm"]["model"], "base_url": cfg["llm"]["base_url"], "cloud": self.service.dest},
            "hotkeys": {"session": "option_right" if self.service.session else "", "command": handy.command_hotkey(), "dictation": handy.dictation_hotkey()},
            "checks": checks, "dry_run": bool(cfg.get("dry_run")),
            "log_transcripts": bool(cfg.get("log_transcripts")),
            "show_only": bool(cfg.get("show_only")),
            "confirm_timeout_s": int(cfg.get("confirm_timeout_s", 90)),
            "email_client": cfg.get("email_client") or "gmail",
            "paused": self.service.live.paused,
        }

    def _switch(self, tag: str) -> None:
        from . import catalog
        from . import llm as llm_mod

        cfg = self.service.cfg
        old = cfg["llm"]["model"] if not self.service.dest else None
        catalog.activate(cfg, tag)
        self.service.dest = config_mod.llm_destination(cfg)
        self.service.agent.llm = llm_mod.from_config(cfg)
        self._tester = None
        if old and old != tag:
            llm_mod.ollama_keep_alive(dict(cfg, llm=dict(cfg["llm"], model=old)), "0")  # free its memory
        self.service._warm()

    def memory(self):
        from .memory import MemoryStore

        mem = getattr(self.service.agent.runner.hands, "memory", None)
        return mem if mem is not None else MemoryStore(cfg=self.service.cfg)

    def memory_state(self) -> Dict[str, Any]:
        from .memory import MemoryFileError

        mem = self.memory()
        try:
            return {"enabled": mem.enabled, "entries": mem.list()}
        except MemoryFileError as e:
            return {"enabled": mem.enabled, "entries": [], "error": str(e)}

    def memory_post(self, path: str, body: Dict[str, Any]):
        from .memory import SOURCE_SETTINGS, MemoryFileError, MemoryRefused

        mem = self.memory()
        try:
            if path == "/api/memory/forget":
                eid = str(body.get("id") or "").strip()
                if not eid:
                    return 400, {"error": "id required"}
                return (200, {"ok": True}) if mem.forget_id(eid) else (404, {"error": "no such entry"})
            if path == "/api/memory/add":
                e = mem.remember(body.get("subject") or "me", body.get("key") or "", body.get("value") or "",
                                 source=SOURCE_SETTINGS)
                return 200, {"ok": True, "entry": e}
            if path == "/api/memory/enabled":
                if not isinstance(body.get("enabled"), bool):
                    return 400, {"error": "enabled must be true or false"}
                for cfg in (self.service.cfg, mem.cfg):  # the store may hold its own dict (dry runs)
                    cfg.setdefault("memory", {})["enabled"] = body["enabled"]
                config_mod.save(self.service.cfg)
                return 200, {"ok": True, "enabled": body["enabled"]}
        except MemoryRefused as e:
            return 400, {"error": str(e)}
        except MemoryFileError as e:
            return 500, {"error": str(e)}
        return 404, {"error": "not found"}

    def post(self, path: str, body: Dict[str, Any]):
        from . import catalog

        if path.startswith("/api/memory/"):
            return self.memory_post(path, body)
        if path.startswith("/api/onboarding/"):
            return self.onboarding_post(path, body)
        if path in ("/api/ui/answer", "/api/pause", "/api/undo", "/api/config"):
            return self.app_post(path, body)
        if path == "/api/session":
            s = self.service.session
            if s is None:
                return 409, {"error": "session mode is off in this server"}
            try:
                s.control(str(body.get("action") or ""))
            except ValueError:
                return 400, {"error": "action must be start, stop, pause, resume or toggle"}
            return 200, s.snapshot()
        if path == "/api/say":
            # A typed command, from the orb's text box or the popover: run it like a spoken one.
            # Works whether or not a voice session is live, and threads into its conversation if so.
            text = str(body.get("text") or "").strip()[:2000]
            if not text:
                return 400, {"error": "text required"}
            s = self.service.session
            if s is not None:
                s.say(text)
            else:
                self.service.submit(text, interrupt=False, force=True)
            return 200, {"ok": True}
        if path == "/api/update/check":
            # A fresh check, cache bypassed, for the "check for updates" button.
            return 200, check_update(force=True)
        if path == "/api/update/open":
            # Open the releases page so the user can download a newer build (the app is not self-updating yet).
            try:
                platform_api.open_url(check_update().get("url"))
            except Exception:
                pass
            return 200, {"ok": True}
        if path == "/api/repo/open":
            # Open the project's GitHub page (fixed URL, no user input).
            try:
                platform_api.open_url(f"https://github.com/{RELEASES_REPO}")
            except Exception:
                pass
            return 200, {"ok": True}
        if path.startswith("/api/brain/"):
            return self._brain_post(path, body)

        tag = str(body.get("tag") or "").strip()
        if path == "/api/models/use":
            if not tag:
                return 400, {"error": "tag required"}
            if catalog.is_installed(tag):
                self._switch(tag)
                return 200, {"ok": True, "active": tag}
            self.downloads.start(tag, on_done=self._switch)
            return 202, {"ok": True, "downloading": tag}
        if path == "/api/models/remove":
            if tag == self.service.cfg["llm"]["model"]:
                return 409, {"error": "That model is active. Switch first."}
            try:
                catalog.remove(tag)
            except Exception as e:
                return 500, {"error": str(e)}
            return 200, {"ok": True}
        if path == "/api/try":
            text = str(body.get("utterance") or "").strip()[:300]
            if not text:
                return 400, {"error": "utterance required"}
            from .runtime import build

            if self._tester is None:
                self._tester = build(self.service.cfg, dry_run=True)
            return 200, self._tester.handle(text).to_dict()
        return 404, {"error": "not found"}

    # ------------------------------------------------------------ brain: cloud vs local

    def _brain_post(self, path: str, body: Dict[str, Any]):
        """The brain pane's cloud-provider flow: pick a provider (OpenRouter, OpenAI,
        Gemini, Anthropic, DeepSeek, or a custom OpenAI-compatible endpoint), validate a
        key, list its models, switch to it, or switch back to the local default. Keeps
        cloud reasoning one paste away. The /openrouter/* paths stay as back-compat aliases."""
        from . import llm as llm_mod

        def resolve(b: Dict[str, Any]):
            """Return (provider_id, base_url, default_model) from the request body."""
            pid = str(b.get("provider") or "openrouter").strip()
            preset = llm_mod.PROVIDERS.get(pid)
            if preset is None:
                return None, None, None
            base = str(b.get("base_url") or "").strip() or preset["base_url"]
            return pid, base.rstrip("/"), preset["default_model"]

        # Generic provider endpoints.
        if path == "/api/brain/provider/validate":
            pid, base, dflt = resolve(body)
            if pid is None:
                return 400, {"ok": False, "error": "Unknown provider."}
            return 200, llm_mod.validate_provider_key(base, str(body.get("key") or ""), dflt)
        if path == "/api/brain/provider/models":
            pid, base, _ = resolve(body)
            if pid is None:
                return 400, {"error": "Unknown provider."}
            return 200, {"models": llm_mod.provider_models(base, str(body.get("key") or ""))}
        if path == "/api/brain/provider/use":
            pid, base, dflt = resolve(body)
            if pid is None:
                return 400, {"error": "Unknown provider."}
            key = str(body.get("key") or "").strip()
            model = str(body.get("model") or "").strip() or dflt
            if pid == "custom" and not base:
                return 400, {"error": "Enter the provider's base URL."}
            if not model:
                return 400, {"error": "Pick or type a model."}
            v = llm_mod.validate_provider_key(base, key, model)
            if not v.get("ok"):
                return 400, {"error": v.get("error") or "That key did not work."}
            if not config_mod.keychain_set(pid, key):
                return 500, {"error": "Could not save the key to the Keychain."}
            self._apply_llm(base, pid, model)
            return 200, {"ok": True, "model": model, "cloud": self.service.dest}

        # Back-compat aliases for the original OpenRouter-only flow.
        if path == "/api/brain/openrouter/validate":
            return 200, llm_mod.validate_openrouter_key(str(body.get("key") or ""))
        if path == "/api/brain/openrouter/models":
            return 200, {"models": llm_mod.openrouter_models(str(body.get("key") or ""))}
        if path == "/api/brain/openrouter/use":
            key = str(body.get("key") or "").strip()
            model = str(body.get("model") or "").strip() or llm_mod.OPENROUTER_DEFAULT_MODEL
            v = llm_mod.validate_openrouter_key(key)
            if not v.get("ok"):
                return 400, {"error": v.get("error") or "That key did not work."}
            if not config_mod.keychain_set("openrouter", key):
                return 500, {"error": "Could not save the key to the Keychain."}
            self._apply_llm(llm_mod.OPENROUTER_API, "openrouter", model)
            return 200, {"ok": True, "model": model, "cloud": self.service.dest}
        if path == "/api/brain/local":
            d = config_mod.DEFAULTS["llm"]
            model = str(body.get("model") or "").strip() or d["model"]
            self._apply_llm(d["base_url"], "", model)
            return 200, {"ok": True, "model": model, "cloud": self.service.dest}
        return 404, {"error": "not found"}

    def _apply_llm(self, base_url: str, account: str, model: str) -> None:
        """Point the running agent at a new endpoint/model and persist it, without going
        through the Ollama catalog (which is local-tag specific)."""
        from . import llm as llm_mod

        cfg = self.service.cfg
        cfg["llm"]["base_url"] = base_url
        cfg["llm"]["api_key_account"] = account
        cfg["llm"]["model"] = model
        config_mod.save(cfg)
        self.service.dest = config_mod.llm_destination(cfg)
        self.service.agent.llm = llm_mod.from_config(cfg)
        self._tester = None


def make_handler(service: AgentService, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    own_origins = {f"http://{h}" for h in allowed_hosts}
    settings = SettingsAPI(service)

    class Handler(BaseHTTPRequestHandler):
        server_version = "voice-agent"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet default access log
            pass

        def _send(self, code: int, body: Any, ctype: str = "application/json") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                # The UI polls and sometimes hangs up mid-response (seen on Windows as
                # WinError 10053). The request is gone; drop it quietly instead of
                # dumping a traceback to the log.
                pass

        def _allowed(self, require_json: bool) -> bool:
            origin = self.headers.get("Origin")
            if origin and not (origin in own_origins and self.path.startswith("/api/")):
                self._send(403, {"error": "browser requests are not allowed"})
                return False
            if self.headers.get("Host", "") not in allowed_hosts:
                self._send(403, {"error": "bad host"})
                return False
            if require_json and "application/json" not in (self.headers.get("Content-Type") or ""):
                self._send(415, {"error": "content type must be application/json"})
                return False
            return True

        def _body(self) -> Optional[Dict[str, Any]]:
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    self._send(413, {"error": "too large"})
                    return None
                return json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, OSError):
                self._send(400, {"error": "invalid JSON"})
                return None

        def _static(self, name: str) -> None:
            # Flat directory, fixed extensions: no traversal possible.
            if not re.fullmatch(r"[a-z0-9_-]+\.(html|css|js|svg|png|gif)", name):
                self._send(404, {"error": "not found"})
                return
            f = APP_DIR_WEB / name
            if not f.is_file():
                self._send(404, {"error": "not found"})
                return
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", STATIC_TYPES[f.suffix])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'; connect-src 'self' ipc: http://ipc.localhost")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if not self._allowed(require_json=False):
                return
            path = self.path.split("?")[0].rstrip("/")
            if path in ("/v1/models", "/models"):
                self._send(200, {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "local"}]})
            elif path == "/settings":
                page = (Path(__file__).parent / "web" / "settings.html").read_bytes()
                self._send(200, page, "text/html; charset=utf-8")
            elif path == "/api/state":
                self._send(200, settings.state())
            elif path == "/api/memory":
                self._send(200, settings.memory_state())
            elif path == "/api/ui":
                snap = service.live.snapshot()
                snap["session"] = service.session.snapshot() if service.session is not None else None
                self._send(200, snap)
            elif path == "/api/activity":
                self._send(200, {"items": service.live.activity_list()})
            elif path == "/api/version":
                self._send(200, check_update())
            elif path == "/api/brain/providers":
                from . import llm as llm_mod
                order = ["openrouter", "openai", "gemini", "anthropic", "deepseek", "custom"]
                out = [{"id": pid, "label": llm_mod.PROVIDERS[pid]["label"],
                        "base_url": llm_mod.PROVIDERS[pid]["base_url"],
                        "default_model": llm_mod.PROVIDERS[pid]["default_model"],
                        "key_url": llm_mod.PROVIDERS[pid]["key_url"],
                        "key_hint": llm_mod.PROVIDERS[pid]["key_hint"],
                        "lists_models": llm_mod.PROVIDERS[pid]["lists_models"]} for pid in order]
                self._send(200, {"providers": out})
            elif path == "/api/onboarding":
                self._send(200, settings.onboarding())
            elif path.startswith("/app/"):
                self._static(path[len("/app/"):])
            elif path in ("/health", ""):
                self._send(200, {"ok": True, "dry_run": bool(service.cfg.get("dry_run")), "busy": service.busy,
                                 "queued": service.jobs.qsize(), "llm": service.cfg["llm"]["base_url"],
                                 "model": service.cfg["llm"]["model"], "cloud": service.dest})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._allowed(require_json=True):
                return
            path = self.path.split("?")[0].rstrip("/")
            body = self._body()
            if body is None:
                return
            if path in ("/v1/chat/completions", "/chat/completions"):
                utterance = extract_utterance(body)
                if utterance:
                    service.submit(utterance)
                if body.get("stream"):
                    chunk = {"id": "chatcmpl-x", "object": "chat.completion.chunk", "created": int(time.time()), "model": MODEL_ID,
                             "choices": [{"index": 0, "delta": {"role": "assistant", "content": HANDY_MARKER}, "finish_reason": "stop"}]}
                    data = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
                    self._send(200, data, "text/event-stream")
                else:
                    self._send(200, completion(HANDY_MARKER, body.get("model") or MODEL_ID))
            elif path.startswith("/api/"):
                code, out = settings.post(path, body)
                self._send(code, out)
            elif path == "/run":
                utterance = str(body.get("utterance") or "").strip()
                if not utterance:
                    self._send(400, {"error": "utterance required"})
                    return
                job = service.submit(utterance, wait=True)
                if job is None or job.done is None:
                    self._send(503, {"error": "busy"})
                    return
                job.done.wait(timeout=600)
                self._send(200, job.result.to_dict() if job.result else {"error": "timed out"})
            else:
                self._send(404, {"error": "not found"})

    return Handler


def serve(cfg: Dict[str, Any], agent: Any, notify: bool = True, live: Optional[LiveState] = None) -> None:
    host = cfg["server"]["host"]
    port = int(cfg["server"]["port"])
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Refusing to listen on a non-loopback address.")
    service = AgentService(cfg, agent, notify=notify, live=live)
    if cfg.get("session", {}).get("enabled", True) and sys.platform == "darwin" and not cfg.get("dry_run"):
        from .session import Session

        service.session = Session(service)
        service.session.ensure()  # watches for a Right Option tap; the mic stays closed until a session starts
    try:
        httpd = LocalHTTPServer((host, port), make_handler(service, port))
    except OSError as e:
        raise SystemExit(f"Can't listen on {host}:{port} ({e.strerror}). Is another `va serve` already running? Check: lsof -i :{port}")
    httpd.daemon_threads = True
    print(f"Parachute listening on http://{host}:{port}/v1  (model: {cfg['llm']['model']} at {cfg['llm']['base_url']}"
          + (", DRY RUN" if cfg.get("dry_run") else "") + ")", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
