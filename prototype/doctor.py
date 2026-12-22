"""`va doctor`: checks every link in the chain and says how to fix each one."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import config as config_mod
from . import handy, osa, platform_api

OK, WARN, FAIL = "ok", "warn", "fail"
Check = Tuple[str, str, str, str]  # (status, name, detail, fix)


def ram_gb() -> int:
    return platform_api.ram_gb()


def recommended_model(ram: int) -> str:
    # SPEC model table, kept in models.json: 16 GB -> Qwen3 4B, 32 GB+ -> Qwen3 8B.
    from .catalog import recommended

    return recommended(ram)["ollama_tag"]


def _get(url: str, timeout: float = 3) -> Any:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _ollama_installed() -> bool:
    """True if the ollama binary exists. Checks PATH and the usual install paths,
    because a GUI-launched app does not inherit the shell PATH (no /opt/homebrew/bin)."""
    if shutil.which("ollama"):
        return True
    return any(os.path.exists(p) for p in ("/opt/homebrew/bin/ollama", "/usr/local/bin/ollama"))


def ollama_models(base_url: str) -> List[str]:
    root = base_url.rstrip("/")
    root = root[: -len("/v1")] if root.endswith("/v1") else root
    data = _get(root + "/api/tags")
    return [m.get("name", "") for m in data.get("models", [])]


def run_checks(cfg: Dict[str, Any]) -> List[Check]:
    checks: List[Check] = []
    port = int(cfg["server"]["port"])

    mac = platform.mac_ver()[0]
    arch = platform.machine()
    ram = ram_gb()
    major = int(mac.split(".")[0]) if mac else 0
    checks.append((OK if major >= 14 else WARN, "macOS", f"{mac} on {arch}, {ram} GB RAM",
                   "" if major >= 14 else "macOS 14 or newer is the tested minimum."))
    if arch != "arm64":
        checks.append((WARN, "Apple Silicon", "Intel Mac: local models will be slow", "Consider OpenRouter: ./va use-openrouter"))

    # Model server
    base = cfg["llm"]["base_url"]
    dest = config_mod.llm_destination(cfg)
    if dest:
        key = config_mod.api_key(cfg)
        checks.append((OK if key else FAIL, "Cloud model", f"{cfg['llm']['model']} via {dest}",
                       "" if key else "No API key in Keychain. Run: ./va use-openrouter"))
    else:
        if ":11434" in base:
            # A reachable tags endpoint proves Ollama is installed and running, so trust
            # that over shutil.which: the menu-bar app launches with the GUI PATH, which
            # usually omits /opt/homebrew/bin, and would miss a Homebrew install.
            try:
                models = ollama_models(base)
                want = cfg["llm"]["model"]
                have = any(m == want or m == want + ":latest" for m in models)
                checks.append((OK if have else FAIL, "Local model", f"{want} " + ("installed" if have else "not downloaded"),
                               "" if have else f"Run: ollama pull {want}"))
            except Exception:
                if _ollama_installed():
                    checks.append((FAIL, "Ollama", "installed but not running", "Run: ollama serve  (or: brew services start ollama)"))
                else:
                    checks.append((FAIL, "Ollama", "not installed", "Run: ./va setup  (or: brew install ollama)"))
        else:
            try:
                _get(base.rstrip("/") + "/models")
                checks.append((OK, "Model server", base, ""))
            except Exception:
                checks.append((FAIL, "Model server", f"can't reach {base}", "Start your local model server."))

    # Agent server
    try:
        h = _get(f"http://127.0.0.1:{port}/health")
        checks.append((OK, "Agent server", f"running on port {port}" + (" (DRY RUN)" if h.get("dry_run") else ""), ""))
    except Exception:
        checks.append((FAIL, "Agent server", f"not running on port {port}", "Run: ./va serve   (or install the login service: ./va service install)"))

    # Handy
    if not handy.installed():
        checks.append((FAIL, "Handy", "not installed", "Install from https://handy.computer, or: brew install --cask handy"))
    else:
        v = handy.version()
        checks.append((OK if handy.version_ok(v) else FAIL, "Handy", f"version {v}" + (", running" if handy.running() else ", not running"),
                       "" if handy.version_ok(v) else "Update Handy to 0.10 or newer (needed for the transcription hook)."))
        hs = handy.hook_status()
        checks.append((OK if hs == "ok" else FAIL, "Handy hook", hs, "" if hs == "ok" else "Run: ./va handy connect"))
        ok, problems = handy.settings_status(port)
        checks.append((OK if ok else FAIL, "Handy settings", "pointed at Parachute" if ok else "; ".join(problems),
                       "" if ok else "Run: ./va handy connect"))
        if ok:
            checks.append((OK, "Hotkeys", f"talk: tap Right Option   one command: {handy.command_hotkey()}   dictation: {handy.dictation_hotkey()}", ""))

    # Browser
    chrome = Path("/Applications/Google Chrome.app").exists()
    checks.append((OK if chrome else WARN, "Chrome", "installed" if chrome else "not installed",
                   "" if chrome else "Gmail search needs Chrome; links open in your default browser."))
    return checks


def _peek(folder: Path) -> None:
    try:
        with os.scandir(folder) as it:
            next(it, None)
    except PermissionError:
        raise RuntimeError(f"macOS blocked reading {folder.name}. Allow it in System Settings > Privacy & Security > Files and Folders.")


def _calendar_probe() -> None:
    """Asks for Calendar access by reading one minute of events (nothing is kept)."""
    from datetime import datetime, timedelta
    from .tools_mac import calendar_run
    now = datetime.now().replace(microsecond=0)
    calendar_run(["list", now.isoformat(), (now + timedelta(minutes=1)).isoformat()], timeout=100)


def _finder_probe() -> None:
    subprocess.run(["osascript", "-e", 'tell application "Finder" to get name of startup disk'],
                   capture_output=True, text=True, timeout=60, check=True)


# One macOS prompt each, in the order the setup screen shows them. Every probe is read-only.
def _app_control_probe() -> None:
    from .tools_mac import calendar_run
    if calendar_run(["ask-accessibility"], timeout=20).strip() != "allowed":
        raise RuntimeError("Turn on Parachute in the Accessibility list macOS just opened, then come back.")


PERMISSIONS: Dict[str, Any] = {
    "Contacts": lambda: osa.run("contacts", ["zzzz-voice-agent-probe"], timeout=60),
    "Reminders": lambda: osa.run("reminders_list", ["zzzz-voice-agent-probe"], timeout=90),
    "Calendar": _calendar_probe,
    "Finder": _finder_probe,
    "App control": _app_control_probe,
    "Downloads": lambda: _peek(Path.home() / "Downloads"),
    "Desktop": lambda: _peek(Path.home() / "Desktop"),
    "Documents": lambda: _peek(Path.home() / "Documents"),
    "Notifications": lambda: osa.notify("Parachute can show notifications.", "Parachute"),
}
_SILENT = {"Calendar": "calendar", "Reminders": "reminders", "Contacts": "contacts", "Finder": "finder",
           "App control": "accessibility"}


def ask_permission(name: str) -> Tuple[bool, str]:
    """Trigger exactly one macOS prompt (or none, if it was already answered). (allowed, detail)."""
    fn = PERMISSIONS.get(name)
    if fn is None:
        raise KeyError(name)
    try:
        fn()
        return True, ""
    except Exception as e:
        msg = str(e)
        if isinstance(e, subprocess.CalledProcessError):
            msg = (e.stderr or "").strip()
        return False, osa.explain(msg, -1743 if "-1743" in msg else None)


def permission_status() -> Dict[str, str]:
    """What is already decided, found without showing any prompt: allowed, denied or undecided.
    Folders and notifications cannot be checked silently, so they are left out."""
    from .tools_mac import calendar_run
    out: Dict[str, str] = {}
    for name, kind in _SILENT.items():
        try:
            out[name] = calendar_run(["perm", kind], timeout=20).strip() or "undecided"
        except Exception:
            continue
    return out


def warm_up_permissions() -> List[Tuple[str, str]]:
    """Command-line setup: ask for each permission in turn (one prompt per step)."""
    results = []
    for name in PERMISSIONS:
        if name in ("Downloads", "Desktop", "Documents") and not (Path.home() / name).is_dir():
            continue
        ok, detail = ask_permission(name)
        results.append((name, "allowed" if ok else "blocked: " + detail))
    return results


def print_checks(checks: List[Check]) -> int:
    icon = {OK: "\u2713", WARN: "!", FAIL: "\u2717"}
    worst = 0
    for status, name, detail, fix in checks:
        print(f"  {icon[status]} {name:<15} {detail}")
        if fix:
            print(f"    {'':<15} fix: {fix}")
        worst = max(worst, {OK: 0, WARN: 1, FAIL: 2}[status])
    return worst
