"""Offline micro-benchmark for extraction, records conversion, query and orchestration latency."""

from __future__ import annotations

import argparse
import cProfile
import json
import pstats
import statistics
import time
from pathlib import Path
from typing import Any, Callable

from grounder.extract.web import extract_json_sync, extract_page_sync, page_from_raw
from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.query import run_query
from grounder_tool.server.core import GrounderCore


def _time_call(fn: Callable[[], Any]) -> tuple[Any, float]:
    start = time.perf_counter()
    value = fn()
    return value, (time.perf_counter() - start) * 1000


def _median(values: list[float]) -> float:
    return round(statistics.median(values), 3) if values else 0.0


def _summary(values: list[float]) -> dict[str, float]:
    if not values:
        return {"median_ms": 0.0, "min_ms": 0.0, "max_ms": 0.0}
    return {"median_ms": _median(values), "min_ms": round(min(values), 3), "max_ms": round(max(values), 3)}


def _fixture_paths(values: list[str]) -> list[Path]:
    if values:
        return [Path(value) for value in values]
    return sorted(Path("tests/fixtures").glob("*.html"))


def measure_fixture(page: Any, path: Path, repeat: int) -> dict[str, Any]:
    page.goto(path.resolve().as_uri(), wait_until="load")
    evaluate: list[float] = []
    records: list[float] = []
    extraction: list[float] = []
    query: list[float] = []
    counts = {"elements": 0, "collections": 0, "rows": 0}
    for _ in range(repeat):
        raw_text, eval_ms = _time_call(lambda: extract_json_sync(page))
        parsed, record_ms = _time_call(lambda: page_from_raw(json.loads(raw_text), page.url, path.stem, "fixture"))
        extracted, extract_ms = _time_call(lambda: extract_page_sync(page, page_id=path.stem, site="fixture"))
        evaluate.append(eval_ms)
        records.append(record_ms)
        extraction.append(extract_ms)
        counts = {
            "elements": len(extracted.elements),
            "collections": len(extracted.collections),
            "rows": sum(len(collection.rows) for collection in extracted.collections),
        }
        if parsed.collections:
            collection = parsed.collections[0]
            columns = [str(item.get("id")) for item in collection.columns[:3]]
            _result, query_ms = _time_call(lambda: run_query(parsed, collection.id, columns=columns, limit=20))
            query.append(query_ms)
    return {
        "fixture": str(path), "bytes": path.stat().st_size, **counts,
        "browser_evaluate": _summary(evaluate), "python_records": _summary(records),
        "extract_page_sync": _summary(extraction), "query": _summary(query),
    }


def measure_fixtures(paths: list[Path], repeat: int) -> list[dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        results = [measure_fixture(page, path, repeat) for path in paths]
        browser.close()
    return results


def bench_page(*, rows: int = 2, next_ref: int | None = 0, prev_ref: int | None = None, offset: int = 0) -> Page:
    elements = [Element(index, "link", f"Link {index}", node_id=f"n{index}", source="dom") for index in range(5)]
    if next_ref is not None:
        elements.append(Element(5, "button", "Next", node_id="next", source="dom"))
    if prev_ref is not None:
        elements.append(Element(6, "button", "Prev", node_id="prev", source="dom"))
    row_items = [
        Row(f"r{offset + index}", key_quality="source_id", cells=[Cell("name", f"Row {offset + index}")])
        for index in range(rows)
    ]
    pager = {
        "next_ref": 5 if next_ref is not None else None,
        "prev_ref": 6 if prev_ref is not None else None,
        "page_label": "",
    }
    collection = Collection(
        "grid-1", "grid", "Orders", [{"id": "name", "label": "Name"}], row_items,
        {"seen": len(row_items), "total": rows * 3, "complete": False, "state": "loaded"}, pager,
    )
    return Page("p", "http://bench.test", "bench", "Bench", [800, 600], [800, 600], elements, collections=[collection])


class LatencyAdapter:
    name = "bench"
    capabilities = {"extract": True, "open_url": True, "click": True}
    capability_notes: dict[str, str] = {}

    def __init__(self, pages: list[Page], extract_cost_ms: float) -> None:
        self.pages = pages
        self.index = 0
        self.extract_cost = extract_cost_ms / 1000
        self.extract_count = 0

    def list_surfaces(self) -> list[dict[str, Any]]:
        return [{"id": "s-1", "kind": "bench", "title": "Bench", "active": True}]

    def open_target(self, kind: str, target: str, disposition: str = "current") -> str:
        return "s-1"

    def extract(self, surface: str) -> Page:
        self.extract_count += 1
        time.sleep(self.extract_cost)
        return self.pages[min(self.index, len(self.pages) - 1)]

    def resolve(self, surface: str, node_id: str) -> dict[str, Any]:
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        self.index = min(self.index + 1, len(self.pages) - 1)
        return {"before": {}, "after": {}}

    def close(self) -> None:
        pass


def measure_open(extract_cost_ms: float) -> dict[str, Any]:
    adapter = LatencyAdapter([bench_page()], extract_cost_ms)
    core = GrounderCore(adapter)
    _out, elapsed = _time_call(lambda: core.open("http://bench.test/"))
    core.close()
    return {"wall_ms": round(elapsed, 3), "extract_calls": adapter.extract_count}


def measure_traversal(extract_cost_ms: float) -> dict[str, Any]:
    pages = [
        bench_page(next_ref=0, offset=0),
        bench_page(next_ref=0, prev_ref=0, offset=2),
        bench_page(next_ref=None, prev_ref=0, offset=4),
    ]
    adapter = LatencyAdapter(pages, extract_cost_ms)
    core = GrounderCore(adapter)
    _out, elapsed = _time_call(lambda: core.query("s-1", "grid-1", columns=["name"], scope="traverse", max_pages=4))
    core.close()
    return {"wall_ms": round(elapsed, 3), "extract_calls": adapter.extract_count}


def measure_orchestration(extract_cost_ms: float) -> dict[str, Any]:
    return {
        "extract_cost_ms": extract_cost_ms,
        "explicit_open": measure_open(extract_cost_ms),
        "three_page_traverse": measure_traversal(extract_cost_ms),
    }


def run_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {"orchestration": measure_orchestration(args.extract_cost_ms)}
    if not args.no_fixtures:
        out["fixtures"] = measure_fixtures(_fixture_paths(args.fixture), args.repeat)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", action="append", default=[], help="HTML fixture path; repeatable")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--extract-cost-ms", type=float, default=50.0)
    parser.add_argument("--no-fixtures", action="store_true")
    parser.add_argument("--profile", action="store_true", help="profile the benchmark with cProfile")
    parser.add_argument("--out", help="write JSON results here")
    args = parser.parse_args(argv)
    if args.profile:
        profiler = cProfile.Profile()
        result = profiler.runcall(run_benchmark, args)
        stats = pstats.Stats(profiler)
        stats.sort_stats("cumulative").print_stats(25)
    else:
        result = run_benchmark(args)
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
