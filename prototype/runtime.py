"""Builds an Agent for a mode: live (real hands, real dialogs) or dry-run."""
from __future__ import annotations

from typing import Any, Dict, Optional

from . import config as config_mod
from . import llm as llm_mod
from .agent import Agent
from .fakes import FakeHands
from .tools import AutoApproveConfirmer, FirstOptionAsker, ToolRunner


def build(cfg: Dict[str, Any], dry_run: Optional[bool] = None, backend: Optional[str] = None,
          llm: Optional[llm_mod.Backend] = None) -> Agent:
    dry = cfg.get("dry_run", False) if dry_run is None else dry_run
    model = llm or llm_mod.from_config(cfg, backend)
    if dry:
        asker = FirstOptionAsker()
        runner = ToolRunner(FakeHands(asker), AutoApproveConfirmer(), asker, dry_run=True)
    else:
        from .tools_mac import MacHands
        from .ui import DialogAsker, DialogConfirmer

        dest = config_mod.llm_destination(cfg)
        asker = DialogAsker(int(cfg.get("confirm_timeout_s", 90)))
        confirmer = DialogConfirmer(int(cfg.get("confirm_timeout_s", 90)), badge=f"Cloud: {dest}" if dest else "")
        runner = ToolRunner(MacHands(cfg, asker), confirmer, asker, dry_run=False)
    return Agent(cfg, runner, model)
