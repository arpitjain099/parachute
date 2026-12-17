"""Model catalog and switching, Handy style: nothing is forced. The app
preselects by RAM, and the user can download, switch to, or remove any model,
or add any other Ollama model by tag."""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import config as config_mod
from .doctor import ram_gb

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "models.json"
OLLAMA = "http://127.0.0.1:11434"


def llm_models() -> List[Dict[str, Any]]:
    data = json.loads(CATALOG.read_text())
    return [m for m in data["models"] if m.get("kind") == "llm" and m.get("ollama_tag")]


def recommended(ram: Optional[int] = None) -> Dict[str, Any]:
    """The largest small or default model whose recommended RAM fits. Bigger
    models stay opt-in: on the user-simulation sets the 8B was about ten times
    slower than the 4B Instruct and acted on more dictated text (see docs/EVAL.md)."""
    ram = ram if ram is not None else ram_gb()
    models = [m for m in llm_models() if m["tier"] in ("small", "default")]
    fitting = [m for m in models if m["recommended_ram_gb"] <= max(ram, 8)]
    return fitting[-1] if fitting else models[0]


def find(name: str) -> Optional[Dict[str, Any]]:
    n = name.strip().lower()
    for m in llm_models():
        if n in (m["id"], m["ollama_tag"], m["display_name"].lower()):
            return m
    return None


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def installed_tags() -> List[str]:
    try:
        with _opener().open(OLLAMA + "/api/tags", timeout=3) as r:
            return [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
    except Exception:
        return []


def is_installed(tag: str, tags: Optional[List[str]] = None) -> bool:
    tags = installed_tags() if tags is None else tags
    return tag in tags or f"{tag}:latest" in tags


def listing(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    tags = installed_tags()
    ram = ram_gb()
    rec = recommended(ram)["id"]
    active = cfg["llm"]["model"] if not config_mod.llm_destination(cfg) else None
    rows = []
    for m in llm_models():
        rows.append(dict(m, installed=is_installed(m["ollama_tag"], tags), active=(m["ollama_tag"] == active),
                         recommended=(m["id"] == rec), fits=(ram == 0 or ram >= m["min_ram_gb"])))
    known = {m["ollama_tag"] for m in llm_models()}
    for t in tags:  # models the user added themselves
        base = t[:-7] if t.endswith(":latest") else t
        if base not in known and "embed" not in base:
            rows.append({"id": base, "display_name": base, "ollama_tag": base, "size_gb": None, "min_ram_gb": 0,
                         "license": "see model card", "blurb": "Added by you.", "installed": True,
                         "active": base == active, "recommended": False, "fits": True, "tier": "custom"})
    return rows


def pull(tag: str, progress: Optional[Callable[[str, float], None]] = None) -> None:
    """Download through Ollama's API, reporting (status, fraction)."""
    req = urllib.request.Request(OLLAMA + "/api/pull", method="POST", data=json.dumps({"model": tag, "stream": True}).encode())
    req.add_header("Content-Type", "application/json")
    with _opener().open(req, timeout=3600) as r:
        for line in r:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("error"):
                raise RuntimeError(ev["error"])
            total, done = ev.get("total"), ev.get("completed")
            frac = (done / total) if total and done else 0.0
            if progress:
                progress(ev.get("status", ""), frac)


def remove(tag: str) -> None:
    req = urllib.request.Request(OLLAMA + "/api/delete", method="DELETE", data=json.dumps({"model": tag}).encode())
    req.add_header("Content-Type", "application/json")
    _opener().open(req, timeout=60).read()


def activate(cfg: Dict[str, Any], tag: str) -> None:
    cfg["llm"].update({"base_url": "http://127.0.0.1:11434/v1", "model": tag, "api_key_account": ""})
    config_mod.save(cfg)


class Downloads:
    """Background downloads for the settings page."""

    def __init__(self):
        self.state: Dict[str, Dict[str, Any]] = {}
        self.lock = threading.Lock()

    def start(self, tag: str, on_done: Optional[Callable[[str], None]] = None) -> None:
        with self.lock:
            if self.state.get(tag, {}).get("running"):
                return
            self.state[tag] = {"running": True, "status": "starting", "fraction": 0.0, "error": None}

        def work():
            try:
                pull(tag, lambda s, f: self.state[tag].update(status=s, fraction=max(f, self.state[tag]["fraction"]) if s.startswith("pulling") else f))
                self.state[tag].update(running=False, status="done", fraction=1.0)
                if on_done:
                    on_done(tag)
            except Exception as e:
                self.state[tag].update(running=False, status="failed", error=str(e))

        threading.Thread(target=work, name=f"pull-{tag}", daemon=True).start()
