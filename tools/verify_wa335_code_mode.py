"""Live wa-335-style one-call code-mode acceptance check against the shopping dev container."""

from __future__ import annotations

import argparse
import json
import socket
import time
from datetime import UTC, datetime
from pathlib import Path

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.web import WebAdapter

REPO = Path(__file__).resolve().parents[1]
DEFAULT_OUT = REPO / "runs" / "tool-v2" / "wa335-code-mode.json"
SCRIPT = r'''
await open('http://localhost:7770/static/frontend/Magento/luma/en_US/images/logo.svg');
const listUrls = [1, 2, 3, 4].map(pageNo => 'http://localhost:7770/sales/order/history/?p=' + pageNo);
const lists = await fetchRows(listUrls, 'Orders', {columns:['Order #','Date'], concurrency:4});
const orders = [];
for (const list of lists) {
  (list.rows || []).forEach((row, index) => {
    const key = list.row_keys[index];
    orders.push({number: row[0], date: String(row[1]), href: (list.links && list.links[key]) || key});
  });
}
checkpoint({orders, hits: [], details_checked: 0}, {remaining: orders.map(order => order.href), stage: 'order detail pages'});
const hits = [];
let detailsChecked = 0;
let stoppedEarly = false;
const sortedDescending = orders.every((order, index) => index === 0 || orders[index - 1].date >= order.date);
for (let start = 0; start < orders.length; start += 8) {
  const chunk = orders.slice(start, start + 8);
  const printUrls = chunk.map(order => order.href.replace('/order/view/', '/order/print/'));
  const details = await fetchRows(printUrls, 'Items Ordered', {columns:['Product Name'], concurrency:8});
  details.forEach((detail, index) => {
    if (!detail.error) detailsChecked++;
    const order = chunk[index];
    if ((detail.rows || []).some(row => /body butter/i.test(String(row[0])))) hits.push({date: order.date, order: order.number});
  });
  const remaining = orders.slice(start + chunk.length).map(order => order.href);
  checkpoint(
    {hits, details_checked: detailsChecked, orders},
    {remaining, stage: remaining.length ? 'order detail pages' : 'complete'}
  );
  stoppedEarly = Boolean(remaining.length && ((hits.length && sortedDescending) || timeLeft() < 8000));
  if (stoppedEarly) break;
}
hits.sort((a, b) => a.date < b.date ? 1 : -1);
return {answer: hits.length ? hits[0].date : null, hits, orders_checked: orders.length, details_checked: detailsChecked, orders_found: orders.length, sorted_descending: sortedDescending, stopped_early: stoppedEarly};
'''



def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def run_check() -> dict[str, object]:
    state = REPO / "data" / "webarena" / "state-shopping.json"
    if not port_open(7770) or not state.exists():
        return {"status": "skipped", "reason": "shopping dev container on 127.0.0.1:7770 or its storage state is unavailable"}
    adapter = WebAdapter(headless=True, storage_state=state, settle_ms=100)
    core = GrounderCore(adapter)
    started = time.perf_counter()
    try:
        out = core.run(SCRIPT)
        wall_ms = (time.perf_counter() - started) * 1000.0
    finally:
        core.close()
    result = {
        "recorded_at": datetime.now(UTC).isoformat(),
        "status": "error" if "error" in out else "ran",
        "output": out,
    }
    if "error" not in out:
        returned = (out.get("data") or {}).get("returned") or {}
        sandbox_ms = (out.get("data") or {}).get("elapsed_ms")
        correct = returned.get("answer") == "2023-01-16" and returned.get("orders_checked") == 37
        result["within_60s_wall"] = wall_ms <= 60_000
        result["acceptance_passed"] = correct and result["within_60s_wall"]
        result["correct_answer"] = correct
        result["one_run_call"] = True
        result["elapsed_ms"] = wall_ms
        result["sandbox_elapsed_ms"] = sandbox_ms
        result["returned"] = returned
        result["operation_durations_ms"] = {
            str(index): item.get("duration_ms")
            for index, item in enumerate((out.get("receipt") or {}).get("operations") or [])
        }
        result["operation_count"] = (out.get("receipt") or {}).get("operation_count")
        result["effects"] = (out.get("receipt") or {}).get("effects")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    result = run_check()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "output"}, sort_keys=True))
    if result.get("status") == "skipped":
        return 0
    return 0 if result.get("acceptance_passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
