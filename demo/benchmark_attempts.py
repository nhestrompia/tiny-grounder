"""Distinguish agent usage limits from launches that can safely be retried."""

import json
import re
import uuid
from pathlib import Path
from typing import Any


QUOTA_ERROR = re.compile(
    r"weekly limit|usage limit|rate.?limit|hit your \d+[- ]hour limit|out of extra usage|"
    r"quota|out of (api )?(credit|tokens)|credit balance", re.I,
)


def zero_usage_launch(record: dict[str, Any]) -> bool:
    """Missing usage, a billed turn or any dispatched tool precludes automatic replacement."""
    return record.get("zero_usage_confirmed") is True and bool(record.get("launch_id")) and all(
        type(record.get(key)) is int and record[key] == 0
        for key in ("input_tokens", "output_tokens", "tool_calls")
    ) and type(record.get("cost_usd")) in (int, float) and record["cost_usd"] == 0


def mark_quota_stop(record: dict[str, Any]) -> None:
    """Stop the schedule. An interrupted attempt that did work remains a scored failure."""
    record.update(success=False, quota_stop=True)
    if zero_usage_launch(record):
        record.update(valid=False, invalid_reason="quota_exhausted")


def _check_launch_traces(path: Path) -> None:
    """A killed runner can leave billed work on disk before writing the attempt."""
    traces = {p.name.rsplit(".", 2)[0] for p in path.parent.glob(f"{path.stem}__*.jsonl")}
    if not traces:
        return
    for archive in path.parent.glob(f"{path.name}.quota-*"):
        previous = json.loads(archive.read_text(encoding="utf-8"))
        if zero_usage_launch(previous):
            traces.discard(previous["launch_id"])
    if traces:
        raise RuntimeError(f"Unverified launch evidence for {path.name}: {sorted(traces)}. "
                           "Preserve the traces and recover the original record or start a fresh schedule.")


def resume_attempt(path: Path) -> dict[str, Any] | None:
    """Keep ambiguous legacy records. Only archive launches with explicit proof of zero usage."""
    if not path.exists():
        _check_launch_traces(path)
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    quota = record.get("invalid_reason") == "quota_exhausted" or QUOTA_ERROR.search(str(record.get("agent_error") or ""))
    if quota and zero_usage_launch(record):
        path.rename(path.with_suffix(f".json.quota-{uuid.uuid4().hex}"))
        _check_launch_traces(path)
        return None
    # A previous interruption must not stop the next invocation. Keep the disk
    # record intact, including any legacy invalid flag for the evidence checker.
    return dict(record, resumed=True)
