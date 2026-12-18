"""Connect Handy (unmodified, no fork) to the agent.

1. The transcription hook at <Handy data>/hooks/transcription swallows any
   text that starts with HANDY_MARKER and passes dictation through. If the
   user already had a hook, it is kept and called for dictation.
2. Handy's settings get a "Voice Agent" post-processing prompt (`${output}`)
   and the Custom provider pointed at this server. The settings file is
   backed up first and can be restored.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import HANDY_MARKER

HANDY_DIR = Path(os.environ.get("HANDY_DATA_DIR", Path.home() / "Library/Application Support/com.pais.handy"))
SETTINGS = HANDY_DIR / "settings_store.json"
HOOK = HANDY_DIR / "hooks" / "transcription"
USER_HOOK = HANDY_DIR / "hooks" / "transcription.user"
HANDY_APP = Path("/Applications/Handy.app")
PROMPT_ID = "voice_agent_command"
PROMPT_NAME = "Voice Agent (commands)"
HOOK_TAG = "# voice-agent hook v1"

HOOK_SCRIPT = f"""#!/bin/sh
{HOOK_TAG}
# Installed by voice-agent. Command-mode replies start with the marker below:
# paste nothing for those. Everything else is dictation and passes through,
# via the hook you had before (transcription.user) if there was one.
input=$(cat; printf x)
input=${{input%x}}
case "$input" in
  "{HANDY_MARKER}"*) exit 0 ;;
esac
dir=$(dirname "$0")
if [ -x "$dir/transcription.user" ]; then
  printf '%s' "$input" | "$dir/transcription.user"
  exit $?
fi
printf '%s' "$input"
"""


def installed() -> bool:
    return HANDY_APP.exists()


def version() -> str:
    try:
        out = subprocess.run(["defaults", "read", str(HANDY_APP / "Contents/Info.plist"), "CFBundleShortVersionString"],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def running() -> bool:
    return subprocess.run(["pgrep", "-f", "Handy.app/Contents/MacOS/handy"], capture_output=True).returncode == 0


def version_ok(v: str) -> bool:
    # The transcription hook shipped in the 0.10 line; earlier builds ignore it.
    try:
        parts = [int(x) for x in v.split(".")[:2]]
    except ValueError:
        return False
    return parts >= [0, 10]


def hook_status() -> str:
    if not HOOK.exists():
        return "missing"
    text = HOOK.read_text(errors="replace")
    if HOOK_TAG not in text:
        return "foreign"
    if not os.access(HOOK, os.X_OK):
        return "not executable"
    return "ok"


def install_hook() -> str:
    HOOK.parent.mkdir(parents=True, exist_ok=True)
    status = hook_status()
    note = ""
    if status == "foreign":
        if USER_HOOK.exists():
            backup = USER_HOOK.with_name(f"transcription.user.bak-{int(time.time())}")
            shutil.move(str(USER_HOOK), str(backup))
        shutil.move(str(HOOK), str(USER_HOOK))
        note = f" Your existing hook was kept as {USER_HOOK.name} and still runs for dictation."
    tmp = HOOK.with_suffix(".tmp")
    tmp.write_text(HOOK_SCRIPT)
    tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    tmp.replace(HOOK)
    return "Installed Handy hook." + note


def remove_hook() -> str:
    if hook_status() in ("ok", "not executable"):
        HOOK.unlink()
        if USER_HOOK.exists():
            shutil.move(str(USER_HOOK), str(HOOK))
            return "Removed the voice-agent hook and restored your previous hook."
        return "Removed the voice-agent hook."
    return "No voice-agent hook installed."


def _load() -> Dict[str, Any]:
    return json.loads(SETTINGS.read_text())


def settings_status(port: int) -> Tuple[bool, List[str]]:
    """(configured, problems)."""
    if not SETTINGS.exists():
        return False, ["Handy has not been set up yet. Open Handy once and finish its onboarding."]
    try:
        s = _load().get("settings", {})
    except (OSError, ValueError):
        return False, ["Handy's settings file can't be read."]
    problems = []
    if not s.get("post_process_enabled"):
        problems.append("post-processing is off")
    if s.get("post_process_provider_id") != "custom":
        problems.append("provider is not Custom")
    custom = next((p for p in s.get("post_process_providers", []) if p.get("id") == "custom"), {})
    want = f"http://127.0.0.1:{port}/v1"
    if custom.get("base_url", "").rstrip("/") != want:
        problems.append(f"Custom provider URL is {custom.get('base_url')!r}, expected {want}")
    if not (s.get("post_process_models", {}) or {}).get("custom"):
        problems.append("no model set for Custom")
    if s.get("post_process_selected_prompt_id") != PROMPT_ID:
        problems.append("the Voice Agent prompt is not selected")
    cmd = (s.get("bindings") or {}).get("transcribe_with_post_process") or {}
    if isinstance(cmd, dict) and cmd.get("current_binding") == SESSION_KEY:
        problems.append("Handy holds Right Option, which now starts a session")
    return not problems, problems


def command_hotkey() -> str:
    try:
        b = _load()["settings"]["bindings"]["transcribe_with_post_process"]
        return b.get("current_binding") or b.get("default_binding") or "option+shift+space"
    except (OSError, ValueError, KeyError):
        return "option+shift+space"


def dictation_hotkey() -> str:
    try:
        b = _load()["settings"]["bindings"]["transcribe"]
        return b.get("current_binding") or b.get("default_binding") or ""
    except (OSError, ValueError, KeyError):
        return ""


COMMAND_HOTKEY = "option+shift+space"  # Handy's default
SESSION_KEY = "option_right"  # tapped to start a session; va-listen owns it, so Handy must not


def configure(port: int) -> str:
    """Point Handy at this server. Handy must not be running, because it keeps
    settings in memory and would overwrite the file."""
    if running():
        raise RuntimeError("Quit Handy first (it would overwrite its settings on exit).")
    if not SETTINGS.exists():
        raise RuntimeError("Handy has no settings yet. Open Handy once, finish its setup, quit it, then run this again.")
    raw = SETTINGS.read_text()
    data = json.loads(raw)
    s = data.setdefault("settings", {})
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = SETTINGS.with_name(f"settings_store.json.voice-agent-backup-{stamp}")
    n = 1
    while backup.exists():  # never overwrite an earlier backup
        n += 1
        backup = SETTINGS.with_name(f"settings_store.json.voice-agent-backup-{stamp}-{n}")
    backup.write_text(raw)

    s["post_process_enabled"] = True
    s["post_process_provider_id"] = "custom"
    providers = s.setdefault("post_process_providers", [])
    custom = next((p for p in providers if p.get("id") == "custom"), None)
    if custom is None:
        custom = {"id": "custom", "label": "Custom", "api_format": "openai", "allow_base_url_edit": True,
                  "models_endpoint": "/models", "supports_structured_output": False}
        providers.append(custom)
    custom["base_url"] = f"http://127.0.0.1:{port}/v1"
    s.setdefault("post_process_models", {})["custom"] = "voice-agent"
    prompts = s.setdefault("post_process_prompts", [])
    prompts[:] = [p for p in prompts if p.get("id") != PROMPT_ID]
    prompts.append({"id": PROMPT_ID, "name": PROMPT_NAME, "prompt": "${output}"})
    s["post_process_selected_prompt_id"] = PROMPT_ID
    # A tap of Right Option starts a session (va-listen hears it). Older versions bound it in
    # Handy for hold-to-talk, which would now fire both; move that back to Handy's default.
    # A hotkey the user picked themselves is left alone.
    cmd = s.get("bindings", {}).get("transcribe_with_post_process")
    if isinstance(cmd, dict) and cmd.get("current_binding") in (None, "", SESSION_KEY):
        cmd["current_binding"] = COMMAND_HOTKEY

    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(SETTINGS)
    return f"Configured Handy (backup: {backup.name})."


def backups() -> List[Path]:
    """Oldest first. The oldest is the state before voice-agent touched Handy."""
    return sorted(HANDY_DIR.glob("settings_store.json.voice-agent-backup-*"), key=lambda p: (p.stat().st_mtime, p.name))


def restore(backup: Optional[Path] = None) -> str:
    if running():
        raise RuntimeError("Quit Handy first.")
    bs = backups()
    target = backup or (bs[0] if bs else None)  # the oldest backup is the pre-voice-agent state
    if not target:
        raise RuntimeError("No voice-agent backup of Handy's settings found.")
    shutil.copy2(str(target), str(SETTINGS))
    return f"Restored Handy settings from {target.name}."


def quit_handy(timeout: float = 10) -> bool:
    subprocess.run(["osascript", "-e", 'tell application "Handy" to quit'], capture_output=True, timeout=15)
    end = time.time() + timeout
    while time.time() < end:
        if not running():
            return True
        time.sleep(0.3)
    return not running()


def launch_handy() -> None:
    subprocess.run(["open", "-a", "Handy"], capture_output=True, timeout=15)
