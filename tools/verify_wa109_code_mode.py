"""Run a live wa-109-style admin aggregation through one code-mode call."""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.web import WebAdapter

ADMIN_URL = "http://localhost:7780/admin/sales/order/"
STATE_PATH = Path("data/webarena/state-shopping_admin.json")
OUT_PATH = Path("runs/tool-v2/wa109-admin-code-mode.json")
EXPECTED_MONTHLY = [
    {"month": "January", "count": 11},
    {"month": "February", "count": 16},
    {"month": "March", "count": 14},
    {"month": "April", "count": 7},
    {"month": "May", "count": 8},
    {"month": "June", "count": 13},
    {"month": "July", "count": 9},
    {"month": "August", "count": 8},
    {"month": "September", "count": 10},
    {"month": "October", "count": 4},
    {"month": "November", "count": 5},
    {"month": "December", "count": 10},
]
# Successful explore128 dev logs for wa-109 report these total agent tool calls.
BASELINE_TOOL_CALLS = {
    "claude-haiku + grounder": 4,
    "codex-gpt-5.6 + grounder": 32,
    "claude-haiku + playwright-mcp": 17,
    "codex-gpt-5.6 + playwright-mcp": 26,
}

SCRIPT = r"""
await open('http://localhost:7780/admin/sales/order/');
let ready = null;
for (let attempt = 0; attempt < 30 && !ready; attempt++) {
  try {
    const probe = await rows('Orders', {columns:['ID'], limit:1, scope:'visible'});
    if ((probe.rows || []).length) ready = probe;
  } catch (e) {}
  if (!ready) await page.evaluate('new Promise(resolve => setTimeout(resolve, 500))');
}
if (!ready) throw new Error('Orders grid did not populate');
const result = await rows('Orders', {
  columns:['ID','Purchase Date','Status'],
  limit:400,
  scope:'traverse',
  max_pages:20
});
const monthNames = ['January','February','March','April','May','June','July','August','September','October','November','December'];
const counts = new Array(12).fill(0);
for (const row of result.rows) {
  const parts = String(row[1]).split('-');
  if (parts[0] === '2022' && row[2] === 'Complete') counts[Number(parts[1]) - 1]++;
}
const monthly = monthNames.map((month, index) => ({month, count: counts[index]}));
checkpoint({monthly}, {stage:'complete'});
return {monthly, rows_scanned: result.rows.length, coverage: result.coverage};
"""


def artifact_for(result: dict[str, object], elapsed_ms: float) -> dict[str, object]:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    returned = data.get("returned") if isinstance(data.get("returned"), dict) else {}
    receipt = result.get("receipt") if isinstance(result.get("receipt"), dict) else {}
    operations = receipt.get("operations") if isinstance(receipt.get("operations"), list) else []
    monthly = returned.get("monthly")
    coverage = returned.get("coverage") if isinstance(returned.get("coverage"), dict) else {}
    accepted = (
        result.get("error") is None
        and monthly == EXPECTED_MONTHLY
        and returned.get("rows_scanned") == 308
        and coverage.get("complete") is True
    )
    return {
        "recorded_at": datetime.now(UTC).isoformat(),
        "site": "webarena shopping-admin dev fixture",
        "target_url": ADMIN_URL,
        "check": "wa-109-style month grouping over Sales > Orders",
        "storage_state": str(STATE_PATH),
        "script": SCRIPT,
        "result": result,
        "elapsed_ms": elapsed_ms,
        "one_run_call": True,
        "internal_operation_count": receipt.get("operation_count"),
        "operation_count": len(operations),
        "operation_durations_ms": {
            str(index): operation.get("duration_ms")
            for index, operation in enumerate(operations)
            if isinstance(operation, dict)
        },
        "effects": receipt.get("effects"),
        "expected_monthly": EXPECTED_MONTHLY,
        "baseline_agent_tool_calls_explore128": BASELINE_TOOL_CALLS,
        "acceptance_passed": accepted,
    }


def write_artifact(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args()
    adapter = WebAdapter(
        headless=True,
        storage_state=str(STATE_PATH),
        settle_ms=100,
    )
    core = GrounderCore(adapter)
    started = time.perf_counter()
    try:
        result = core.run(SCRIPT)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
    finally:
        core.close()
    payload = artifact_for(result, elapsed_ms)
    write_artifact(args.out, payload)
    summary = {
        key: payload[key]
        for key in (
            "acceptance_passed",
            "elapsed_ms",
            "one_run_call",
            "operation_count",
            "operation_durations_ms",
        )
    }
    summary["status"] = "ran" if result.get("error") is None else result.get("error", {}).get("code")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if payload["acceptance_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
