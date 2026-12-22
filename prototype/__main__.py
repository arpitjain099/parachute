"""Command line: ./va <command>. Run ./va help for the list."""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config as config_mod
from . import doctor, handy, platform_api

ROOT = Path(__file__).resolve().parent.parent
LAUNCH_LABEL = "com.voice-agent.server"
LAUNCH_PLIST = Path.home() / "Library/LaunchAgents" / f"{LAUNCH_LABEL}.plist"

OPENROUTER_URL = "https://openrouter.ai/api/v1"
# Open-weight models first: the project's default stays open source even in the cloud.
OPENROUTER_DEFAULT = "qwen/qwen3-235b-a22b-2507"


# ------------------------------------------------------------------ helpers

def ask(question: str, default: bool = True, assume_yes: bool = False) -> bool:
    if assume_yes or not sys.stdin.isatty():
        return default
    suffix = " [Y/n] " if default else " [y/N] "
    while True:
        ans = input(question + suffix).strip().lower()
        if not ans:
            return default
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False


def choose(question: str, options: List[str], default: int = 0, assume_yes: bool = False) -> int:
    if assume_yes or not sys.stdin.isatty():
        return default
    print(question)
    for i, o in enumerate(options, 1):
        print(f"  {i}. {o}" + ("  (recommended)" if i - 1 == default else ""))
    while True:
        ans = input(f"Choose 1-{len(options)} [{default + 1}]: ").strip()
        if not ans:
            return default
        if ans.isdigit() and 1 <= int(ans) <= len(options):
            return int(ans) - 1


def step(title: str) -> None:
    print(f"\n== {title}")


def server_up(port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def ollama_running(base_url: str) -> bool:
    try:
        doctor.ollama_models(base_url)
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ commands

def exit_with_app(pid: str, every: float = 2.0) -> None:
    """The Mac app passes its pid. If the app goes away without stopping us (a crash, a
    force quit, or a kill that the PyInstaller launcher could not pass on), exit too, so the
    next launch does not quietly reuse a stale server."""
    if not pid.isdigit():
        return

    def watch() -> None:
        while True:
            time.sleep(every)
            if not _pid_alive(int(pid)):
                os._exit(0)

    threading.Thread(target=watch, name="app-watch", daemon=True).start()


def _pid_alive(pid: int) -> bool:
    """Whether a process is still running. On Windows os.kill(pid, 0) is unreliable (and can
    terminate the process), so probe the handle directly; elsewhere use signal 0."""
    if sys.platform == "win32":
        import ctypes

        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102  # still running; WAIT_OBJECT_0 (0) means it has exited
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False  # gone, or no access and most likely gone
        try:
            return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else


def cmd_serve(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    from .runtime import build
    from .server import serve

    if args.dry_run:
        cfg["dry_run"] = True
    if args.port:
        cfg["server"]["port"] = args.port
    ok, problems = handy.settings_status(int(cfg["server"]["port"])) if handy.installed() else (False, ["Handy not installed"])
    if not ok:
        print("Note: Handy isn't connected yet (" + "; ".join(problems) + "). Run ./va handy connect. "
              "You can still test with ./va say \"...\"")
    from .live import LiveState

    live = LiveState()
    agent = build(cfg, live=live)
    exit_with_app(os.environ.get("VA_APP_PID", ""))
    serve(cfg, agent, notify=not args.quiet, live=live)
    return 0


def cmd_say(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    from .runtime import build

    text = " ".join(args.text).strip()
    if not text:
        print('Usage: ./va say "open safari"')
        return 2
    if args.model:
        cfg = dict(cfg, llm=dict(cfg["llm"], model=args.model))
    agent = build(cfg, dry_run=True if args.dry_run else None, backend="fake" if args.no_llm else None)
    res = agent.handle(text)
    if args.json:
        print(json.dumps(res.to_dict(), indent=2))
    else:
        mode = "dry run" if (args.dry_run or cfg.get("dry_run")) else "live"
        print(f"[{res.source}, {mode}, {res.latency_ms:.0f} ms] {res.message}")
        for r in res.results:
            flag = "ran" if r.executed else ("declined" if r.blocked_reason == "declined by user" else "blocked")
            print(f"   {r.tool}({json.dumps(r.args)[:120]})  {r.risk}  {flag}" + (f"  {r.blocked_reason}" if r.blocked_reason and flag != "declined" else ""))
    return 1 if res.error else 0


def cmd_memory(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    from .memory import MemoryFileError, MemoryRefused, MemoryStore, SOURCE_SETTINGS

    store = MemoryStore(cfg=cfg)
    action, rest = args.action or "list", list(args.rest)
    try:
        if action == "list":
            entries = store.list()
            if not entries:
                print("Nothing remembered yet. Say \"remember that my email is ...\" or use: ./va memory add SUBJECT KEY VALUE")
                return 0
            print(f"Memory ({'on' if store.enabled else 'OFF'}) at {store.path}")
            subject = None
            for e in entries:
                if e["subject"] != subject:
                    subject = e["subject"]
                    print(f"\n{'You' if subject == 'me' else subject.title()}")
                print(f"  [{e['id']}] {e['key']}: {e['value']}   ({e['source']}, {e['updated'][:10]})")
            return 0
        if action == "add":
            if len(rest) < 3:
                print('Usage: ./va memory add SUBJECT KEY VALUE   (SUBJECT is "me" or a name; quote multi-word parts)')
                return 2
            e = store.remember(rest[0], rest[1], " ".join(rest[2:]), source=SOURCE_SETTINGS)
            print(f"{e['action'].capitalize()}: [{e['id']}] {e['subject']} / {e['key']}: {e['value']}")
            return 0
        if action == "forget":
            if not rest:
                print("Usage: ./va memory forget ID   (see ./va memory list)")
                return 2
            ref = " ".join(rest)
            hits = store.match_forget(ref)
            if not hits:
                print(f"Nothing matches '{ref}'.")
                return 1
            if len(hits) > 1:
                for e in hits:
                    print(f"  [{e['id']}] {e['subject']} / {e['key']}: {e['value']}")
                if not (args.yes or ask(f"Forget all {len(hits)}?", default=False)):
                    print("Kept everything.")
                    return 1
            store.forget(ref if len(hits) > 1 else hits[0]["id"])
            print(f"Forgot {len(hits)} item(s).")
            return 0
        if action == "clear":
            n = len(store.list())
            if not n:
                print("Memory is already empty.")
                return 0
            if not (args.yes or ask(f"Forget all {n} remembered item(s)? This can't be undone.", default=False)):
                print("Kept everything.")
                return 1
            print(f"Forgot {store.clear()} item(s).")
            return 0
    except (MemoryRefused, MemoryFileError) as ex:
        print(str(ex))
        return 1
    print("Usage: ./va memory [list|add SUBJECT KEY VALUE|forget ID|clear]")
    return 2


def cmd_eval(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    from .eval import DEFAULT_SET, run_eval

    if args.model:
        cfg["llm"]["model"] = args.model
    backend = "fake" if args.backend == "fake" else None
    if backend is None and not config_mod.llm_destination(cfg) and ":11434" in cfg["llm"]["base_url"] and not ollama_running(cfg["llm"]["base_url"]):
        print("Ollama isn't running. Start it with: brew services start ollama  (or use --backend fake)")
        return 2
    summary = run_eval(cfg, backend=backend, path=Path(args.file) if args.file else DEFAULT_SET,
                       category=args.category, limit=args.limit, verbose=args.verbose)
    print(json.dumps(summary, indent=2))
    return 0 if summary["gate"] == "PASS" else 1


def cmd_doctor(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    print("Parachute doctor")
    worst = doctor.print_checks(doctor.run_checks(cfg))
    if args.permissions:
        print("\nAsking macOS for permissions (approve each prompt):")
        for name, status in doctor.warm_up_permissions():
            print(f"  {name:<14} {status}")
    print("\nAll good." if worst == 0 else "\nFix the items marked \u2717, then run ./va doctor again." if worst == 2 else "\nWorking, with warnings.")
    return 0 if worst < 2 else 1


def cmd_handy(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    port = int(cfg["server"]["port"])
    if args.action == "status":
        ok, problems = handy.settings_status(port)
        print(f"Handy {handy.version() or 'not installed'}; hook: {handy.hook_status()}; settings: " + ("connected" if ok else "; ".join(problems)))
        return 0 if ok and handy.hook_status() == "ok" else 1
    if args.action == "connect":
        return 0 if connect_handy(cfg, assume_yes=args.yes) else 1
    if args.action == "disconnect":
        was_running = handy.running()
        if was_running and not (ask("Handy must quit to restore its settings. Quit it now?", True, args.yes) and handy.quit_handy()):
            print("Quit Handy and run this again.")
            return 1
        print(handy.remove_hook())
        try:
            print(handy.restore())
        except RuntimeError as e:
            print(e)
        if was_running:
            handy.launch_handy()
        return 0
    return 2


def connect_handy(cfg: Dict[str, Any], assume_yes: bool = False) -> bool:
    port = int(cfg["server"]["port"])
    if not handy.installed():
        print("Handy isn't installed. Get it from https://handy.computer (or: brew install --cask handy), "
              "open it once to grant microphone and accessibility access, then run: ./va handy connect")
        return False
    v = handy.version()
    if not handy.version_ok(v):
        print(f"Handy {v} is too old; update to 0.10 or newer.")
        return False
    if not handy.SETTINGS.exists():
        print("Handy hasn't been set up yet. Opening it now: finish its onboarding (microphone, accessibility, a speech model), then run ./va handy connect again.")
        handy.launch_handy()
        return False
    print(handy.install_hook())
    ok, _ = handy.settings_status(port)
    if ok:
        print("Handy settings already point at Parachute.")
        return True
    was_running = handy.running()
    if was_running:
        if not ask("Handy needs to quit for a moment so its settings can be updated (a backup is kept). Quit and reopen it?", True, assume_yes):
            print("Skipped. Run ./va handy connect when ready.")
            return False
        if not handy.quit_handy():
            print("Handy didn't quit. Quit it from the menu bar and run ./va handy connect again.")
            return False
    print(handy.configure(port))
    if was_running or ask("Open Handy now?", True, assume_yes):
        handy.launch_handy()
    print(f"Talk: tap Right Option. One command: hold {handy.command_hotkey()}  (dictation stays on {handy.dictation_hotkey() or 'its usual key'})")
    return True


def cmd_use_local(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    cfg["llm"]["base_url"] = args.url or "http://127.0.0.1:11434/v1"
    cfg["llm"]["api_key_account"] = ""
    if args.model:
        cfg["llm"]["model"] = args.model
    config_mod.save(cfg)
    print(f"Using local model {cfg['llm']['model']} at {cfg['llm']['base_url']}. Restart the server: ./va service restart (or rerun ./va serve).")
    return 0


def cmd_use_openrouter(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    account = "openrouter"
    if not config_mod.keychain_get(account) or args.new_key:
        print("Paste your OpenRouter API key when asked (input hidden). It is stored only in the macOS Keychain.")
        # `security ... -w` with no value prompts on the terminal, so the key never
        # appears in a process list or in this program's memory.
        if not platform_api.keychain_set_prompt(config_mod.KEYCHAIN_SERVICE, account) or not config_mod.keychain_get(account):
            print("No key was saved.")
            return 1
    cfg["llm"]["base_url"] = OPENROUTER_URL
    cfg["llm"]["api_key_account"] = account
    cfg["llm"]["model"] = args.model or OPENROUTER_DEFAULT
    config_mod.save(cfg)
    print(f"Using {cfg['llm']['model']} on OpenRouter. Requests now leave this Mac; notifications and confirmations "
          f"show 'Cloud: openrouter.ai'. Switch back any time: ./va use-local")
    return 0


def cmd_config(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    if args.set:
        key, _, value = args.set.partition("=")
        node = cfg
        parts = key.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        try:
            node[parts[-1]] = json.loads(value)
        except ValueError:
            node[parts[-1]] = value
        print(f"Saved {config_mod.save(cfg)}")
    print(json.dumps(cfg, indent=2))
    return 0


def _plist(cfg: Dict[str, Any]) -> Dict[str, Any]:
    py = str(ROOT / ".venv/bin/python")
    LOG = config_mod.LOG_DIR
    return {
        "Label": LAUNCH_LABEL,
        "ProgramArguments": [py, "-m", "prototype", "serve"],
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOG / "server.log"),
        "StandardErrorPath": str(LOG / "server.log"),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONUNBUFFERED": "1"},
    }


def cmd_service(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    uid = os.getuid()
    target = f"gui/{uid}/{LAUNCH_LABEL}"
    if args.action == "install":
        config_mod.LOG_DIR.mkdir(parents=True, exist_ok=True)
        LAUNCH_PLIST.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["launchctl", "bootout", target], capture_output=True)
        with LAUNCH_PLIST.open("wb") as f:
            plistlib.dump(_plist(cfg), f)
        res = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(LAUNCH_PLIST)], capture_output=True, text=True)
        if res.returncode != 0:
            print("launchctl: " + res.stderr.strip())
            return 1
        for _ in range(30):
            if server_up(int(cfg["server"]["port"])):
                print(f"Server running and starts at login. Logs: {config_mod.LOG_DIR / 'server.log'}")
                return 0
            time.sleep(0.5)
        print(f"Service installed but not answering yet. Check {config_mod.LOG_DIR / 'server.log'}")
        return 1
    if args.action == "uninstall":
        subprocess.run(["launchctl", "bootout", target], capture_output=True)
        if LAUNCH_PLIST.exists():
            LAUNCH_PLIST.unlink()
        print("Login service removed.")
        return 0
    if args.action == "restart":
        res = subprocess.run(["launchctl", "kickstart", "-k", target], capture_output=True, text=True)
        print("Restarted." if res.returncode == 0 else "Service not installed. Run: ./va service install")
        return res.returncode
    up = server_up(int(cfg["server"]["port"]))
    print(f"Login service: {'installed' if LAUNCH_PLIST.exists() else 'not installed'}; server: {'running' if up else 'not running'}")
    return 0


def print_models(cfg: Dict[str, Any]) -> None:
    from . import catalog

    dest = config_mod.llm_destination(cfg)
    print(f"This Mac: {doctor.ram_gb()} GB RAM." + (f"  Active brain: {cfg['llm']['model']} on {dest} (cloud)." if dest else ""))
    for m in catalog.listing(cfg):
        marks = []
        if m["active"]:
            marks.append("ACTIVE")
        if m["recommended"]:
            marks.append("recommended")
        if not m["fits"]:
            marks.append(f"needs {m['min_ram_gb']} GB RAM")
        size = f"{m['size_gb']:.1f} GB" if m.get("size_gb") else ""
        state = "downloaded" if m["installed"] else "not downloaded"
        print(f"  {'*' if m['active'] else ' '} {m['id']:<20} {m['display_name']:<18} {size:>7}  {state:<15} {', '.join(marks)}")
        print(f"    {'':<20} {m.get('blurb', '')}  [{m.get('license', '')}]")
    print("\nSwitch: ./va models use <id>   Remove: ./va models remove <id>   Any Ollama model: ./va models use <ollama tag>")
    print(f"Or in the browser: http://127.0.0.1:{cfg['server']['port']}/settings  (while the server runs)")


def cmd_models(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    from . import catalog

    if not ollama_running("http://127.0.0.1:11434/v1"):
        print("Ollama isn't running. Start it: brew services start ollama   (install: ./va setup)")
        return 1
    if args.action in (None, "list"):
        print_models(cfg)
        return 0
    if not args.name:
        print(f"Usage: ./va models {args.action} <id or ollama tag>")
        return 2
    m = catalog.find(args.name)
    tag = m["ollama_tag"] if m else args.name.strip()
    if args.action == "use":
        if m and doctor.ram_gb() and doctor.ram_gb() < m["min_ram_gb"]:
            if not ask(f"{m['display_name']} wants {m['min_ram_gb']} GB RAM and this Mac has {doctor.ram_gb()} GB. Use it anyway?", False):
                return 1
        if not catalog.is_installed(tag):
            size = f" ({m['size_gb']} GB)" if m else ""
            print(f"Downloading {tag}{size}...")
            last = [-1]

            def show(status: str, frac: float) -> None:
                pct = int(frac * 100)
                if pct != last[0] and status.startswith("pulling"):
                    last[0] = pct
                    print(f"\r  {pct:3d}%", end="", flush=True)
            try:
                catalog.pull(tag, show)
            except Exception as e:
                print(f"\nDownload failed: {e}")
                return 1
            print("\r  done   ")
        catalog.activate(cfg, tag)
        print(f"Now using {tag}." + (" Restart the background service to pick it up: ./va service restart" if LAUNCH_PLIST.exists() else ""))
        return 0
    if args.action == "remove":
        if tag == cfg["llm"]["model"]:
            print("That model is active. Switch to another first: ./va models use <id>")
            return 1
        try:
            catalog.remove(tag)
        except Exception as e:
            print(f"Couldn't remove {tag}: {e}")
            return 1
        print(f"Removed {tag}.")
        return 0
    return 2


def cmd_log(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    path = config_mod.LOG_DIR / "agent.jsonl"
    if not path.exists():
        print("No log yet.")
        return 0
    for line in path.read_text().splitlines()[-args.n:]:
        print(line)
    if not cfg.get("log_transcripts"):
        print("(Transcripts are not logged. To help improve the test set: ./va config --set log_transcripts=true)")
    return 0


def cmd_setup(args: argparse.Namespace, cfg: Dict[str, Any]) -> int:
    y = args.yes
    print("Parachute setup. Every step can be rerun; nothing is deleted.")

    step("1/6 This Mac")
    ram = doctor.ram_gb()
    rec = doctor.recommended_model(ram)
    print(f"  {ram} GB RAM; recommended local model: {rec} (you can pick another next)")

    step("2/6 Brain (language model)")
    from . import catalog

    llms = [m for m in catalog.llm_models() if ram == 0 or ram >= m["min_ram_gb"]]
    rec_i = next((i for i, m in enumerate(llms) if m["ollama_tag"] == rec), 0)
    options = [f"Local: {m['display_name']}, {m['size_gb']} GB download. {m['blurb']}" for m in llms]
    options += ["OpenRouter with your own key (cloud; open-weight model by default)",
                "Another OpenAI-compatible server already running (LM Studio, llama.cpp server)"]
    pick = choose("Which brain? (change any time: ./va models)", options, rec_i, y)
    if pick < len(llms):
        model = llms[pick]["ollama_tag"]
        if not shutil.which("ollama"):
            if not shutil.which("brew"):
                print("  Ollama isn't installed and Homebrew isn't available. Install Ollama from https://ollama.com, then rerun ./va setup.")
                return 1
            if not ask("  Install Ollama (open source, MIT) with Homebrew?", True, y):
                print("  Skipped. Install Ollama later and rerun ./va setup.")
                return 1
            subprocess.run(["brew", "install", "ollama"], check=False)
        if not ollama_running("http://127.0.0.1:11434/v1"):
            subprocess.run(["brew", "services", "start", "ollama"], check=False)
            for _ in range(40):
                if ollama_running("http://127.0.0.1:11434/v1"):
                    break
                time.sleep(0.5)
        if not ollama_running("http://127.0.0.1:11434/v1"):
            print("  Ollama didn't start. Try: ollama serve   then rerun ./va setup.")
            return 1
        if cmd_models(argparse.Namespace(action="use", name=model), cfg) != 0:
            return 1
    elif pick == len(llms):
        if cmd_use_openrouter(argparse.Namespace(model=None, new_key=False), cfg) != 0:
            return 1
    else:
        url = input("  Base URL (e.g. http://127.0.0.1:1234/v1): ").strip() if sys.stdin.isatty() else ""
        model = input("  Model name: ").strip() if sys.stdin.isatty() else ""
        if not url or not model:
            print("  Need both. Rerun ./va setup.")
            return 1
        cfg["llm"].update({"base_url": url, "model": model, "api_key_account": ""})
    print(f"  Saved {config_mod.save(cfg)}")

    step("3/6 Handy (speech to text, hotkeys)")
    connected = connect_handy(cfg, assume_yes=y)

    step("4/6 Agent server")
    if ask("  Run the agent server in the background and start it at login?", True, y):
        cmd_service(argparse.Namespace(action="install"), cfg)
    else:
        print("  Start it yourself when testing: ./va serve")

    step("5/6 macOS permissions")
    print("  Each one shows a single macOS prompt. Allow only what you want.")
    known = doctor.permission_status()
    for name in doctor.PERMISSIONS:
        if known.get(name) == "allowed":
            print(f"  {name:<14} already allowed")
            continue
        if ask(f"  Ask for {name} access now?", name != "Notifications", y):
            ok, detail = doctor.ask_permission(name)
            print(f"  {name:<14} " + ("allowed" if ok else "blocked: " + detail))

    step("6/6 Check")
    worst = doctor.print_checks(doctor.run_checks(cfg))
    if connected and worst < 2:
        hk = handy.command_hotkey()
        print(f"""
Ready. Try it:
  1. Tap Right Option and say "open Calculator" (or hold {hk} for one command).
  2. Then "volume thirty", "remind me to stretch in ten minutes" (asks first), "email John about lunch".
  Dictation hotkey ({handy.dictation_hotkey() or 'your usual key'}) still types text as before.
  No mic needed to test: ./va say "open calculator"   (add --dry-run to change nothing)
""")
    return 0 if worst < 2 else 1


# ------------------------------------------------------------------ entry

def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="va", description="Parachute: local voice commands for macOS (Phase 0 prototype)")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("setup", help="guided onboarding: model, Handy, server, permissions")
    s.add_argument("-y", "--yes", action="store_true", help="accept recommended choices")

    s = sub.add_parser("serve", help="run the server Handy talks to (foreground)")
    s.add_argument("--dry-run", action="store_true", help="use fake tools: nothing on the Mac changes")
    s.add_argument("--port", type=int)
    s.add_argument("--quiet", action="store_true", help="no notifications")

    s = sub.add_parser("say", help="run one command from text, no microphone needed")
    s.add_argument("text", nargs="+")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--no-llm", action="store_true", help="fast intents and skills only")
    s.add_argument("--json", action="store_true")
    s.add_argument("--model", help="use this model for this one command (settings unchanged)")

    s = sub.add_parser("eval", help="score the command test set in dry-run mode")
    s.add_argument("--backend", choices=["config", "fake"], default="config")
    s.add_argument("--model")
    s.add_argument("--category")
    s.add_argument("--limit", type=int)
    s.add_argument("--file")
    s.add_argument("-v", "--verbose", action="store_true")

    s = sub.add_parser("doctor", help="check every part and say how to fix it")
    s.add_argument("--permissions", action="store_true", help="also trigger macOS permission prompts")

    s = sub.add_parser("handy", help="connect Handy to the agent")
    s.add_argument("action", choices=["connect", "disconnect", "status"])
    s.add_argument("-y", "--yes", action="store_true")

    s = sub.add_parser("use-local", help="use a local OpenAI-compatible server (Ollama by default)")
    s.add_argument("--model")
    s.add_argument("--url")

    s = sub.add_parser("use-openrouter", help="use OpenRouter with your own key (stored in Keychain)")
    s.add_argument("--model")
    s.add_argument("--new-key", action="store_true")

    s = sub.add_parser("service", help="background server that starts at login")
    s.add_argument("action", choices=["install", "uninstall", "restart", "status"])

    s = sub.add_parser("models", help="list, download, switch or remove local models")
    s.add_argument("action", nargs="?", choices=["list", "use", "remove"])
    s.add_argument("name", nargs="?")

    s = sub.add_parser("config", help="show or change settings")
    s.add_argument("--set", metavar="KEY=VALUE", help="e.g. llm.model=qwen3:8b or confirm_timeout_s=120")

    s = sub.add_parser("memory", help="see or edit what the assistant remembers")
    s.add_argument("action", nargs="?", choices=["list", "add", "forget", "clear"])
    s.add_argument("rest", nargs="*")
    s.add_argument("-y", "--yes", action="store_true", help="skip the y/N question")

    s = sub.add_parser("log", help="recent commands")
    s.add_argument("-n", type=int, default=20)

    sub.add_parser("undo", help="undo the last file move or trash")

    args = p.parse_args(argv)
    if not args.cmd:
        p.print_help()
        return 0
    cfg = config_mod.load()
    if args.cmd == "undo":
        args = argparse.Namespace(text=["undo"], dry_run=False, no_llm=True, json=False)
        return cmd_say(args, cfg)
    handlers = {
        "setup": cmd_setup, "serve": cmd_serve, "say": cmd_say, "eval": cmd_eval, "doctor": cmd_doctor,
        "handy": cmd_handy, "use-local": cmd_use_local, "use-openrouter": cmd_use_openrouter,
        "service": cmd_service, "config": cmd_config, "log": cmd_log, "models": cmd_models, "memory": cmd_memory,
    }
    return handlers[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
