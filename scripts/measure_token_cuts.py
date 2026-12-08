"""Deterministic offline token/latency measurement for compact tool outputs.

Uses synthetic scripted pages only. Token counts are bytes/4 unless tiktoken is available.
"""
from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.receipts import compact_act_receipt, compact_open_receipt
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.snapshot import snapshot_data
from tests.test_server_query_traversal import ScriptedAdapter, positional_pages
from tests.test_snapshot_budget import web_page

try:
    import tiktoken
except Exception:  # pragma: no cover - optional measurement dependency
    tiktoken = None

_ENCODER = tiktoken.get_encoding("cl100k_base") if tiktoken is not None else None


def compact_bytes(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def tokens(value) -> float:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    if _ENCODER is not None:
        return len(_ENCODER.encode(raw.decode("utf-8")))
    return len(raw) / 4


def measure_read_rows() -> dict[str, float]:
    core = GrounderCore(ScriptedAdapter(positional_pages("table")))
    try:
        out = core.read_rows("grid-1", columns=["customer"], scope="traverse", max_pages=3)
        return {"bytes": compact_bytes(out), "tokens": tokens(out)}
    finally:
        core.close()


def measure_snapshot_and_find() -> dict[str, dict[str, float]]:
    page = web_page()
    core = GrounderCore(ScriptedAdapter([page]))
    try:
        snap = core.snapshot(text="Café", budget=2000)
        find = core.find_text("Café", k=5)
    finally:
        core.close()
    return {
        "snapshot": {"bytes": compact_bytes(snap), "tokens": tokens(snap)},
        "find": {"bytes": compact_bytes(find), "tokens": tokens(find)},
    }


def open_receipt_input() -> dict:
    return {
        "status": "arrived",
        "identity": {"url": "https://shop.test/cat", "title": "Products"},
        "post_state": {"url": "https://shop.test/cat", "title": "Products", "collections": [], "navigation": [], "controls": []},
        "path_taken": [],
        "breadcrumb": [],
        "heading": "Products",
        "collection": {
            "handle": "C1", "name": "Products", "kind": "cards", "state": "loaded", "ready": None,
            "visible": 12, "total": 120, "complete": False,
            "fields": [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
            "sample_refs": [],
        },
        "first_relevant_row": {"key": "p1", "cells": {"title": {"text": "Alpha"}, "price": {"value": 10, "currency_symbol": "$"}}},
    }


def act_receipt_input() -> dict:
    return {
        "status": "done", "action": {"op": "click", "ref": "web-1:e2"}, "dispatched": True,
        "url": "https://shop.test/cat", "title": "Products", "url_changed": False,
        "target": {"ref": "web-1:e2"}, "collections": [],
        "post_state": {"collections": [], "navigation": [], "controls": []},
    }


def measure_receipts() -> dict[str, dict[str, float]]:
    open_out = compact_open_receipt(open_receipt_input())
    act_out = compact_act_receipt(act_receipt_input())
    return {
        "open": {"bytes": compact_bytes(open_out), "tokens": tokens(open_out)},
        "act": {"bytes": compact_bytes(act_out), "tokens": tokens(act_out)},
    }


def measure_snapshot_time() -> dict[str, float]:
    page = web_page()
    state = SurfaceState("s", "test", "window")
    commit_page(state, page)
    times = []
    for _ in range(5):
        started = time.perf_counter()
        snapshot_data(state, page, text="Café", budget=2000)
        times.append(time.perf_counter() - started)
    return {"median_ms": statistics.median(times) * 1000, "min_ms": min(times) * 1000}


def main() -> int:
    measurements = {
        "read_rows": measure_read_rows(),
        **measure_snapshot_and_find(),
        "receipts": measure_receipts(),
        "snapshot_data_time": measure_snapshot_time(),
        "token_metric": "cl100k" if _ENCODER is not None else "bytes/4",
    }
    print(json.dumps(measurements, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
