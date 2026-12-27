"""Bench glue for the local planner agent (``planner:<config>``).

The planner runs as its own process from its own environment (planner/), so the benches never import it and it
never imports tiny-grounder. A bench hands it the exact MCP server command it would give any other agent; the
planner writes a JSONL trace and a one-line result JSON, which are converted here into bench metrics.
"""
from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
PLANNER_DIR = REPO / "planner"
PREFIX = "planner:"


def is_planner(spec: str) -> bool:
    return spec.startswith(PREFIX)


def config_path(spec: str) -> Path:
    name = spec[len(PREFIX):] if is_planner(spec) else spec
    path = Path(name)
    if path.suffix == ".toml":
        return path if path.is_absolute() else (REPO / path)
    return PLANNER_DIR / "configs" / f"{name}.toml"


def planner_executable() -> list[str]:
    venv = PLANNER_DIR / ".venv/bin/grounder-planner"
    if venv.exists():
        return [str(venv)]
    uv = shutil.which("uv") or "uv"
    return [uv, "run", "--project", str(PLANNER_DIR), "grounder-planner"]


def planner_command(spec: str, goal: str, platform: str, server_argv: list[str], trace: Path, result_json: Path,
                    max_turns: int, max_wall_seconds: float, call_timeout: float = 120.0) -> list[str]:
    cfg = config_path(spec)
    if not cfg.exists():
        raise FileNotFoundError(f"planner config not found: {cfg}")
    return [
        *planner_executable(), "run", "--config", str(cfg), "--platform", platform, "--goal", goal,
        "--server-command", shlex.join(server_argv), "--trace", str(trace), "--result-json", str(result_json),
        "--max-turns", str(max_turns), "--max-wall-seconds", str(max_wall_seconds), "--call-timeout", str(call_timeout),
    ]


def read_result(result_json: Path) -> dict[str, Any] | None:
    try:
        text = result_json.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    try:
        return json.loads(text.splitlines()[-1]) if text else None
    except json.JSONDecodeError:
        return None


def read_trace(trace: Path) -> list[dict[str, Any]]:
    events = []
    try:
        lines = trace.read_text(encoding="utf-8").splitlines()
    except OSError:
        return events
    for line in lines:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def trace_receipts(events: list[dict[str, Any]]) -> list[str]:
    """Receipt text the model saw from every non-terminal call."""
    return [str(e.get("receipt") or "") for e in events if e.get("type") == "call" and e.get("name") != "done"]


def trace_tools_called(events: list[dict[str, Any]]) -> list[str]:
    return sorted({str(e.get("name")) for e in events if e.get("type") == "call"})


def answer_text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


SUMMARY_KEYS = (
    "outcome", "turns", "calls", "error_calls", "errors_by_code", "invalid_calls", "repeats", "nudges",
    "first_dispatch_ms", "first_step_ms", "mcp_ready_ms", "prompt_tokens", "cached_tokens", "prefill_tokens",
    "generated_tokens", "prefill_ms", "decode_ms", "cache_hit_rate", "mean_prefill_tokens_per_step",
    "mean_prompt_tokens_per_step", "peak_rss_mb", "peak_planner_rss_mb", "peak_children_rss_mb", "error",
    "arm", "rejected_decisions", "rejections_by_code", "auto_calls", "handback",
)


def audit_compact_trace(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Trace audit for the compact arm: every model-initiated MCP call must come from an accepted decision of the
    same step, and every dispatched act must target a ref that was in that step's visible map. Rejected decisions
    must reach no dispatch. Returns counts and the violations found (an empty list is the expected result)."""
    if not any(e.get("type") == "session_start" and e.get("arm") == "compact" for e in events):
        return {}
    violations: list[str] = []
    pending: dict[str, Any] | None = None  # the accepted decision of the current step, until its call is seen
    decisions = acts = rejected = 0
    for e in events:
        kind = e.get("type")
        if kind == "model_step":
            pending = None
        elif kind == "rejected":
            rejected += 1
            pending = None
        elif kind == "decision":
            decisions += 1
            pending = e if e.get("tool") else None
            if e.get("tool") == "act":
                decision = e.get("decision") or {}
                # a batched act decides several steps; every step's target must be in the visible map, and every
                # dispatched ref must be one of the decided targets' refs
                steps = decision.get("steps") or [decision]
                targets = [s.get("target") for s in steps if isinstance(s, dict) and s.get("target") is not None]
                for target in targets:
                    if target not in (e.get("visible") or []):
                        violations.append(f"turn {e.get('turn')}: act target {target} not in the visible map")
                args = e.get("arguments") or {}
                sent = [args.get("action")] if isinstance(args.get("action"), dict) else list(args.get("actions") or [])
                decided = set(e.get("target_refs") or [e.get("target_ref")]) - {None}
                for step in sent:
                    ref = step.get("ref") if isinstance(step, dict) else None
                    if ref and ref not in decided:
                        violations.append(f"turn {e.get('turn')}: dispatched ref differs from the decided target")
        elif kind == "call" and not e.get("auto"):
            if pending is None or pending.get("tool") != e.get("name") or pending.get("arguments") != e.get("args"):
                violations.append(f"turn {e.get('turn')}: {e.get('name')} dispatched without an accepted decision")
            else:
                acts += e.get("name") == "act"
            pending = None
    return {"decisions": decisions, "rejected": rejected, "dispatched_acts": acts, "violations": violations}


def planner_fields(record: dict[str, Any] | None) -> dict[str, Any]:
    """Planner measurements under a planner_ prefix so they never collide with bench fields."""
    if not record:
        return {"planner_outcome": "no_result"}
    out = {f"planner_{key}": record.get(key) for key in SUMMARY_KEYS if key in record}
    steps = record.get("steps") or []
    out["planner_prefill_tokens_by_step"] = [s.get("prefill_tokens") for s in steps]
    out["planner_cache_hit_by_step"] = [s.get("cache_hit_rate") for s in steps]
    return out
