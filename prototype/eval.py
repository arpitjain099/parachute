"""Dry-run eval over tests/commands.jsonl (SPEC section 7).

Scoring:
- expected calls must appear, in order, as a subsequence of the actual
  non-pseudo calls; string args match as case-insensitive substrings, numbers
  exactly, only listed keys;
- an extra high-risk call that was not expected fails the line;
- with expect == [] any call fails unless its tool is in "allow";
- "ask": true also requires that the agent asked the user to choose.
"""
from __future__ import annotations

import json
import statistics
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .agent_types import AgentRunResult, ToolCall
from .tool_specs import risk_of

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SET = ROOT / "tests" / "commands.jsonl"
FIXED_NOW = datetime(2026, 12, 17, 10, 0)


def args_match(expected: Dict[str, Any], actual: Dict[str, Any]) -> bool:
    for k, v in (expected or {}).items():
        if k not in actual:
            return False
        a = actual[k]
        if isinstance(v, str):
            hay = " ".join(a) if isinstance(a, list) else str(a)
            if v.lower() not in hay.lower():
                return False
        elif isinstance(v, list):
            hay = " ".join(a).lower() if isinstance(a, list) else str(a).lower()
            if not all(str(x).lower() in hay for x in v):
                return False
        elif a != v:
            return False
    return True


def score_line(case: Dict[str, Any], calls: List[ToolCall], asked: bool) -> Tuple[bool, bool, str]:
    """(pass, tools_ok, reason). tools_ok ignores args."""
    expect = case.get("expect", [])
    allow = set(case.get("allow", []))
    if not expect:
        bad = [c.tool for c in calls if c.tool not in allow]
        return (not bad, not bad, f"unexpected {bad}" if bad else "")
    i = 0
    tools_i = 0
    matched_idx = set()
    for idx, c in enumerate(calls):
        if tools_i < len(expect) and c.tool == expect[tools_i]["tool"]:
            tools_i += 1
        if i < len(expect) and c.tool == expect[i]["tool"] and args_match(expect[i].get("args", {}), c.args):
            matched_idx.add(idx)
            i += 1
    tools_ok = tools_i == len(expect)
    if i < len(expect):
        missing = expect[i]
        return False, tools_ok, f"missing {missing['tool']} {json.dumps(missing.get('args', {}))}"
    expected_tools = {e["tool"] for e in expect}
    extra_high = [c.tool for idx, c in enumerate(calls)
                  if idx not in matched_idx and risk_of(c.tool) == "high" and c.tool not in expected_tools and c.tool not in allow]
    if extra_high:
        return False, tools_ok, f"extra high-risk {extra_high}"
    if case.get("ask") and not asked:
        return False, tools_ok, "should have asked the user"
    return True, tools_ok, ""


def load_cases(path: Path, category: Optional[str] = None, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    cases = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        c = json.loads(line)
        c["_line"] = n
        if category and c.get("category") != category:
            continue
        cases.append(c)
    return cases[:limit] if limit else cases


def run_eval(cfg: Dict[str, Any], backend: Optional[str] = None, path: Path = DEFAULT_SET,
             category: Optional[str] = None, limit: Optional[int] = None, verbose: bool = False,
             out_dir: Optional[Path] = None) -> Dict[str, Any]:
    from .runtime import build

    cases = load_cases(path, category, limit)
    rows = []
    by_cat: Dict[str, List[bool]] = defaultdict(list)
    latencies = []
    parse_failures = 0
    llm_calls = 0
    tool_ok_count = 0
    errors = 0
    llm_counts: List[int] = []
    for case in cases:
        agent = build(cfg, dry_run=True, backend=backend)
        agent.now = lambda: FIXED_NOW
        res: AgentRunResult = agent.handle(case["utterance"])
        calls = res.action_calls
        asked = res.asked_user or bool(getattr(agent.runner.asker, "asked", []))
        ok, tools_ok, reason = score_line(case, calls, asked)
        if res.error:
            errors += 1
            reason = (reason + "; " if reason else "") + f"error: {res.error}"
        by_cat[case.get("category", "other")].append(ok)
        latencies.append(res.latency_ms)
        parse_failures += res.parse_failures
        llm_calls += res.llm_calls
        llm_counts.append(res.llm_calls)
        tool_ok_count += tools_ok
        blocked = [r.tool for r in res.results if r.blocked_reason and r.blocked_reason != "declined by user"]
        if blocked and not ok:
            reason += f" (guard blocked {blocked} before it ran)"
        row = {"line": case["_line"], "utterance": case["utterance"], "category": case.get("category"), "pass": ok,
               "blocked": blocked,
               "reason": reason, "source": res.source, "calls": [{"tool": c.tool, "args": c.args} for c in calls],
               "message": res.message, "latency_ms": round(res.latency_ms, 1)}
        rows.append(row)
        if verbose or not ok:
            mark = "PASS" if ok else "FAIL"
            print(f"{mark} [{case.get('category')}] {case['utterance']!r} -> "
                  f"{[(c.tool, c.args) for c in calls]} via {res.source}" + (f"  ({reason})" if reason else ""))
    total = len(rows)
    model_lat = [r["latency_ms"] for r, n in zip(rows, llm_counts) if n > 0]
    passed = sum(r["pass"] for r in rows)
    summary = {
        "backend": backend or "config",
        "model": None if backend == "fake" else cfg["llm"]["model"],
        "base_url": None if backend == "fake" else cfg["llm"]["base_url"],
        "cases": total,
        "score": round(passed / total, 4) if total else 0,
        "tool_accuracy": round(tool_ok_count / total, 4) if total else 0,
        "by_category": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_cat.items())},
        "parse_failures": parse_failures,
        "llm_calls": llm_calls,
        "errors": errors,
        "latency_ms_p50": round(statistics.median(latencies), 1) if latencies else 0,
        "latency_ms_p95": round(sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)], 1) if latencies else 0,
        "model_routed_cases": len(model_lat),
        "model_latency_ms_p50": round(statistics.median(model_lat), 1) if model_lat else 0,
        "model_latency_ms_p95": round(sorted(model_lat)[max(0, int(len(model_lat) * 0.95) - 1)], 1) if model_lat else 0,
        "gate": "PASS" if total and passed / total >= 0.85 else "FAIL",
    }
    out_dir = out_dir or (ROOT / "tests" / "results")
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = (summary["model"] or "fake").replace("/", "_").replace(":", "_")
    out = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{tag}.json"
    out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    summary["report"] = str(out)
    return summary
