"""Official-score joining and outcome tables for benchmark attempt logs."""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SCORES_FILE = "scores.jsonl"
LOGS_DIR = "logs"


class ScoreboardError(ValueError):
    """The official scorer output cannot be joined exactly once to every attempt."""


def atomic_write_text(path: str | Path, text: str) -> None:
    """Publish a complete file with a same-directory atomic rename."""
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def validate_official_score(row: dict[str, Any]) -> None:
    """A missing or invalid evaluator result is an infrastructure error, not a task failure."""
    score = row.get("score")
    status = row.get("status")
    if (isinstance(score, bool) or not isinstance(score, (int, float))
            or not math.isfinite(score) or not 0 <= score <= 1):
        raise ScoreboardError(f"invalid official score for {row.get('run')}: {score!r}")
    if not isinstance(status, str) or not status.strip() or status.startswith("eval_error"):
        raise ScoreboardError(f"invalid official status for {row.get('run')}: {status!r}")


def validate_expected_attempts(records: Iterable[dict[str, Any]], tasks: list[str], agents: list[str],
                               arms: list[str], repeats: int = 1) -> None:
    """Require every selected task/agent/arm/repeat, including cells absent from all artifacts.

    Other attempts are allowed so a resumed or narrowed selection can share an output directory.
    """
    if not tasks or not agents or not arms or repeats < 1:
        raise ScoreboardError("expected tasks, agents, arms and repeats must be nonempty")
    counts: dict[tuple, int] = defaultdict(int)
    for record in records:
        key = (record.get("task_id", record.get("task")), record.get("agent"),
               record.get("arm") or record.get("config"), record.get("repeat", 0))
        counts[key] += 1
    expected = {(task, agent, arm, repeat) for task in tasks for agent in agents for arm in arms
                for repeat in range(repeats)}
    missing = sorted(key for key in expected if not counts[key])
    duplicates = sorted(key for key in expected if counts[key] > 1)
    if missing or duplicates:
        raise ScoreboardError(f"expected attempt coverage failed: missing={missing}; duplicate={duplicates}")


def load_attempt_records(out: str | Path) -> list[dict[str, Any]]:
    """Load cli_bench records and attach their log-stem run id without mutating the files."""
    root = Path(out) / LOGS_DIR
    records = []
    for path in sorted(root.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        record["_run_id"] = path.stem
        records.append(record)
    return records


def read_scores(path: str | Path) -> dict[str, dict[str, Any]]:
    """Read scores.jsonl, rejecting duplicate attempts instead of silently choosing one."""
    scores: dict[str, dict[str, Any]] = {}
    duplicates: list[str] = []
    score_path = Path(path)
    for line_number, line in enumerate(score_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ScoreboardError(f"{score_path}:{line_number}: malformed official score JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ScoreboardError(f"{score_path}:{line_number}: official score must be an object")
        run = str(row.get("run") or "")
        if not run:
            raise ScoreboardError(f"{score_path}:{line_number}: official score has no run id")
        if run in scores:
            duplicates.append(run)
        scores[run] = row
    if duplicates:
        raise ScoreboardError(f"duplicate official score(s): {sorted(set(duplicates))}")
    for row in scores.values():
        validate_official_score(row)
    return scores


def join_official_scores(records: Iterable[dict[str, Any]], scores: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Return copies of records with exactly one official score joined to each attempt.

    Missing, duplicate (handled by read_scores) and unjoined score rows are all hard errors: a summary that
    silently falls back to the harness completion bit is measuring a different event.
    """
    records = list(records)
    missing = [record.get("_run_id", "<unknown>") for record in records if record.get("_run_id") not in scores]
    if missing:
        raise ScoreboardError(f"missing official score(s) for attempt(s): {missing}")
    used = {record["_run_id"] for record in records}
    extra = sorted(run for run in scores if run not in used)
    if extra:
        raise ScoreboardError(f"official score(s) do not match any attempt log: {extra}")

    joined = []
    for record in records:
        score = scores[record["_run_id"]]
        validate_official_score(score)
        # Legacy score files predate launch IDs. New files must bind the exact launch.
        if "launch_id" in score and score["launch_id"] != record.get("launch_id"):
            raise ScoreboardError(f"official score is for a different launch of {record['_run_id']}")
        item = dict(record)
        item["harness_success"] = bool(record.get("success"))
        item["official_score"] = float(score.get("score", 0.0))
        item["official_status"] = str(score.get("status", ""))
        item["success"] = item["official_score"] >= 1.0
        joined.append(item)
    return joined


def _sum(records: Iterable[dict[str, Any]], key: str) -> int:
    return int(sum(int(record.get(key) or 0) for record in records))


def _cached_read(record: dict[str, Any]) -> int:
    return int(record.get("cache_read_tokens") or record.get("cache_read_input_tokens") or 0)


def _cache_creation(record: dict[str, Any]) -> int:
    return int(record.get("cache_creation_tokens") or record.get("cache_creation_input_tokens") or 0)


def _uncached(record: dict[str, Any]) -> int:
    if record.get("uncached_input_tokens") is not None:
        return int(record["uncached_input_tokens"])
    total = int(record.get("input_tokens") or 0)
    return max(0, total - _cached_read(record) - _cache_creation(record))


def _group_rows(records: list[dict[str, Any]], keys: tuple[str, ...]) -> dict[tuple[str, ...], list[dict[str, Any]]]:
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[tuple(str(record.get(key, "")) for key in keys)].append(record)
    return groups


def _summary_row(label_cells: list[str], rows: list[dict[str, Any]]) -> str:
    wins = sum(bool(row["success"]) for row in rows)
    total_input = _sum(rows, "input_tokens")
    uncached = sum(_uncached(row) for row in rows)
    cache_read = sum(_cached_read(row) for row in rows)
    cache_write = sum(_cache_creation(row) for row in rows)
    per_success = f"{total_input / wins:,.0f}" if wins else "-"
    cells = [
        *label_cells,
        f"{wins}/{len(rows)}",
        str(len(rows)),
        f"{_sum(rows, 'tool_calls'):,}",
        f"{_sum(rows, 'tool_errors'):,}",
        f"{_sum(rows, 'tool_chars'):,}",
        f"{total_input:,}",
        f"{uncached:,}",
        f"{cache_read:,}",
        f"{cache_write:,}",
        per_success,
    ]
    return "| " + " | ".join(cells) + " |"


def official_scoreboard_markdown(records: list[dict[str, Any]]) -> str:
    """Per-arm, per-attempt and discordance accounting for score-joined records."""
    header = (
        "| scope | agent | arm | official success | attempts | calls | errors | tool chars | input total | "
        "uncached input | cache read | cache creation | input / official success |"
    )
    divider = "|---|---|---|---|---|---|---|---|---|---|---|---|---|"
    lines = ["## Official scoreboard", "", header, divider]
    for (arm,), rows in sorted(_group_rows(records, ("arm",)).items()):
        lines.append(_summary_row(["arm total", "-", arm], rows))
    for (agent, arm), rows in sorted(_group_rows(records, ("agent", "arm")).items()):
        lines.append(_summary_row(["agent arm", agent, arm], rows))

    lines += [
        "",
        "### Attempts",
        "",
        "| run | task | agent | arm | official | harness | official status | calls | errors | tool chars | input total | uncached input | cache read | cache creation |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for record in sorted(records, key=lambda item: item["_run_id"]):
        lines.append(
            "| {run} | {task} | {agent} | {arm} | {official} | {harness} | {status} | {calls} | {errors} | {chars} | {total} | {uncached} | {read} | {write} |".format(
                run=record["_run_id"],
                task=record.get("task_id", ""),
                agent=record.get("agent", ""),
                arm=record.get("arm") or record.get("config", ""),
                official=f"{record.get('official_score', 0.0):g}",
                harness="1" if record.get("harness_success") else "0",
                status=record.get("official_status", ""),
                calls=int(record.get("tool_calls") or 0),
                errors=int(record.get("tool_errors") or 0),
                chars=int(record.get("tool_chars") or 0),
                total=int(record.get("input_tokens") or 0),
                uncached=_uncached(record),
                read=_cached_read(record),
                write=_cache_creation(record),
            )
        )

    harness_pass_official_fail = [r["_run_id"] for r in records if r.get("harness_success") and not r.get("success")]
    harness_fail_official_pass = [r["_run_id"] for r in records if not r.get("harness_success") and r.get("success")]
    lines += [
        "",
        "### Harness/official discordance",
        "",
        f"- harness pass / official fail: {len(harness_pass_official_fail)}"
        + ((": " + ", ".join(sorted(harness_pass_official_fail))) if harness_pass_official_fail else ""),
        f"- harness fail / official pass: {len(harness_fail_official_pass)}"
        + ((": " + ", ".join(sorted(harness_fail_official_pass))) if harness_fail_official_pass else ""),
    ]
    return "\n".join(lines)
