"""Distinguish agent usage limits from launches that can safely be retried."""

import glob
import json
import re
import uuid
from pathlib import Path
from typing import Any


QUOTA_ERROR = re.compile(
    r"weekly limit|usage limit|rate.?limit|hit your \d+[- ]hour limit|out of extra usage|"
    r"quota|out of (api )?(credit|tokens)|credit balance", re.I,
)


AUTH_ERROR = re.compile(r"failed to authenticate|authentication failed|authentication error", re.I)


def authentication_failed(record: dict[str, Any]) -> bool:
    return bool(AUTH_ERROR.search(str(record.get("agent_error") or "")))


def mark_auth_stop(record: dict[str, Any]) -> None:
    record.update(success=False, auth_stop=True)
    if zero_usage_launch(record):
        record.update(valid=False, invalid_reason="authentication_failed")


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


def load_attempt(path: Path) -> dict[str, Any] | None:
    """Reconcile the logical attempt with its launch traces before skipping or retrying it."""
    record = None
    if path.exists():
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or not record:
            raise ValueError(f"Invalid attempt record: {path.name}")
    traces = {p.name.rsplit(".", 2)[0] for p in path.parent.glob(f"{glob.escape(path.stem)}__*.jsonl")}
    if record is not None:
        traces.discard(record.get("launch_id"))
    if not traces:
        return record
    for archive in path.parent.glob(f"{glob.escape(path.name)}.quota-*"):
        previous = json.loads(archive.read_text(encoding="utf-8"))
        if zero_usage_launch(previous):
            traces.discard(previous["launch_id"])
    if traces:
        raise RuntimeError(f"Unverified launch evidence for {path.name}: {sorted(traces)}. "
                           "Preserve the traces and recover the original record or start a fresh schedule.")
    return record


def resume_attempt(path: Path) -> dict[str, Any] | None:
    """Keep ambiguous legacy records. Only archive launches with explicit proof of zero usage."""
    record = load_attempt(path)
    if record is None:
        return None
    quota = record.get("invalid_reason") == "quota_exhausted" or QUOTA_ERROR.search(str(record.get("agent_error") or ""))
    if (quota or record.get("invalid_reason") == "authentication_failed" or authentication_failed(record)) and zero_usage_launch(record):
        path.rename(path.with_suffix(f".json.quota-{uuid.uuid4().hex}"))
        return None
    # A previous interruption must not stop the next invocation. Keep the disk
    # record intact, including any legacy invalid flag for the evidence checker.
    return dict(record, resumed=True)
