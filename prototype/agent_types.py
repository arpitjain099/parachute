from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# "read" | "low" | "high"
RiskLevel = str


@dataclass(frozen=True)
class ToolCall:
    tool: str
    args: Dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        import json

        return self.tool + json.dumps(self.args, sort_keys=True)


@dataclass
class ToolExecutionResult:
    tool: str
    args: Dict[str, Any]
    risk: RiskLevel
    executed: bool
    dry_run: bool
    ok: bool = True
    output: Any = None
    blocked_reason: Optional[str] = None
    confirmed: bool = False
    shown: bool = False  # "Show me" mode: described, not performed
    latency_ms: float = 0.0


@dataclass
class AgentRunResult:
    utterance: str
    source: str  # fast_intent | skill:<name> | llm | none | error
    calls: List[ToolCall] = field(default_factory=list)
    results: List[ToolExecutionResult] = field(default_factory=list)
    message: str = ""
    asked_user: bool = False
    stopped: bool = False  # replaced by a newer command before it finished
    parse_failures: int = 0
    llm_calls: int = 0
    error: Optional[str] = None
    latency_ms: float = 0.0
    read_only: bool = False  # "... and do whatever it says": only reading tools run

    @property
    def action_calls(self) -> List[ToolCall]:
        from .tool_specs import PSEUDO_TOOLS

        return [c for c in self.calls if c.tool not in PSEUDO_TOOLS]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "utterance": self.utterance,
            "source": self.source,
            "calls": [{"tool": c.tool, "args": c.args} for c in self.calls],
            "results": [
                {
                    "tool": r.tool,
                    "risk": r.risk,
                    "executed": r.executed,
                    "ok": r.ok,
                    "confirmed": r.confirmed,
                    "blocked_reason": r.blocked_reason,
                    "output": r.output if isinstance(r.output, (str, int, float, list, dict, type(None))) else str(r.output),
                }
                for r in self.results
            ],
            "message": self.message,
            "asked_user": self.asked_user,
            "parse_failures": self.parse_failures,
            "llm_calls": self.llm_calls,
            "error": self.error,
            "latency_ms": round(self.latency_ms, 1),
        }
