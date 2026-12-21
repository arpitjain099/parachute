"""User settings. Plain JSON in Application Support; API keys live only in the
macOS Keychain (AGENTS.md rule 8)."""
from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

APP_DIR = Path(os.environ.get("VOICE_AGENT_HOME", Path.home() / "Library/Application Support/voice-agent"))
CONFIG_PATH = APP_DIR / "config.json"
STATE_DIR = APP_DIR / "state"
LOG_DIR = APP_DIR / "logs" if os.environ.get("VOICE_AGENT_HOME") else Path.home() / "Library/Logs/voice-agent"
KEYCHAIN_SERVICE = "voice-agent"

# Sentinel the server returns to Handy. The Handy hook swallows any text that
# starts with it, so command-mode transcripts are never pasted.
HANDY_MARKER = "[[voice-agent]]"

DEFAULTS: Dict[str, Any] = {
    "llm": {
        # Any OpenAI-compatible endpoint: Ollama, LM Studio, llama.cpp server,
        # OpenRouter. Local by default.
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen3:4b-instruct",
        # Keychain account holding the API key (service "voice-agent"). Empty
        # means no key, which is right for local servers.
        "api_key_account": "",
        "timeout_s": 60,
        "temperature": 0,
    },
    "server": {"host": "127.0.0.1", "port": 8765},
    "dry_run": False,
    "confirm_timeout_s": 90,
    "max_steps": 12,
    "browser": "Google Chrome",
    # Where email drafts open: "gmail" (Gmail in Chrome) or "mail" (Apple Mail).
    "email_client": "gmail",
    "search_url": "https://www.google.com/search?q=",
    "user_name": "",
    # Local memory of facts the user asked it to keep (APP_DIR/memory.json).
    "memory": {"enabled": True},
    # Opt-in local log of transcript, chosen tools and outcome (SPEC beta).
    "log_transcripts": False,
}


def _merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: Optional[Path] = None) -> Dict[str, Any]:
    path = path or CONFIG_PATH
    cfg = copy.deepcopy(DEFAULTS)
    if path.exists():
        try:
            cfg = _merge(cfg, json.loads(path.read_text()))
        except (OSError, ValueError) as e:
            raise SystemExit(f"Config file {path} is not valid JSON: {e}. Fix it or delete it to reset.")
    # 6 was the default before apps could be driven step by step (read, act, check);
    # a saved 6 is that old default, not a choice.
    if cfg.get("max_steps") == 6:
        cfg["max_steps"] = DEFAULTS["max_steps"]
    # Environment overrides, handy for one-off runs and tests.
    if os.environ.get("VA_DRY_RUN") in ("1", "true", "yes"):
        cfg["dry_run"] = True
    if os.environ.get("VA_LLM_BASE_URL"):
        cfg["llm"]["base_url"] = os.environ["VA_LLM_BASE_URL"]
    if os.environ.get("VA_LLM_MODEL"):
        cfg["llm"]["model"] = os.environ["VA_LLM_MODEL"]
    if not cfg.get("user_name"):
        cfg["user_name"] = _full_name()
    return cfg


def save(cfg: Dict[str, Any], path: Optional[Path] = None) -> Path:
    path = path or CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = {k: v for k, v in cfg.items() if k != "user_name" or v}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(stored, indent=2) + "\n")
    tmp.replace(path)
    return path


def _full_name() -> str:
    try:
        out = subprocess.run(["id", "-F"], capture_output=True, text=True, timeout=2).stdout.strip()
        return out
    except (OSError, subprocess.SubprocessError):
        return ""


def api_key(cfg: Dict[str, Any]) -> str:
    account = cfg["llm"].get("api_key_account") or ""
    if not account:
        return ""
    return keychain_get(account)


def keychain_get(account: str) -> str:
    try:
        res = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def llm_destination(cfg: Dict[str, Any]) -> Optional[str]:
    """Host name when requests leave the machine, else None (SPEC: cloud badge)."""
    url = cfg["llm"]["base_url"]
    return None if is_loopback(url) else (urlparse(url).hostname or url)
