"""Builds an Agent for a mode: live (real hands, real dialogs) or dry-run."""
from __future__ import annotations

from typing import Any, Dict, Optional

from . import config as config_mod
from . import llm as llm_mod
from .agent import Agent
from .fakes import FakeHands
from .tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner


def build(cfg: Dict[str, Any], dry_run: Optional[bool] = None, backend: Optional[str] = None,
          llm: Optional[llm_mod.Backend] = None, live: Any = None) -> Agent:
    """live: a LiveState from the server. With it, confirmations and choices show
    in the Mac app when one of its windows is open (dialogs otherwise)."""
    dry = cfg.get("dry_run", False) if dry_run is None else dry_run
    model = llm or llm_mod.from_config(cfg, backend)
    if dry:
        asker = FirstOptionAsker()
        runner = ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True)
    else:
        from . import platform_api
        from .ui import DialogAsker, DialogConfirmer

        dest = config_mod.llm_destination(cfg)
        timeout = int(cfg.get("confirm_timeout_s", 90))
        asker = DialogAsker(timeout)
        confirmer = DialogConfirmer(timeout, badge=f"Cloud: {dest}" if dest else "")
        if live is not None:
            from .live import WebAsker, WebConfirmer

            asker = WebAsker(live, asker, timeout)
            confirmer = WebConfirmer(live, confirmer, timeout)
        runner = ToolRunner(platform_api.build_hands(cfg, asker), confirmer, asker, dry_run=False,
                            show_only=bool(cfg.get("show_only", False)))
    return Agent(cfg, runner, model)
