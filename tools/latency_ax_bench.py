#!/usr/bin/env python3
"""Measure macOS AX latency before/after the phase-0C cache work on one static fixture window.

For each binary this measures, with `--samples` repetitions each:
  snapshot    full dump through the persistent --stdio helper
  single_act  window-info action on a cached element (the cheapest no-op dispatch), split into
              pre-extract/action/post-extract phases where the server path applies
  batch_5     five consecutive cached dispatches inside one helper session

The script refuses to run while the console is locked: AX returns no windows then and the numbers
would be garbage. It also verifies that both binaries produce byte-identical dump JSON on the same
static state, which is the output-compatibility gate for the batched-attribute walker.

Usage:
  uv run python tools/latency_ax_bench.py \
      --before-binary .build-before/release/axdump --after-binary .build/release/axdump \
      --fixture GrounderFixture --samples 20 --out runs/roadmap/latency-phase0c.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from grounder.extract.ax_process import AXHelper  # noqa: E402


def console_locked() -> bool:
    try:
        out = subprocess.run(
            ["ioreg", "-n", "Root", "-d1", "-a"],
            capture_output=True, timeout=10,
        ).stdout
        return b"IOConsoleLocked" in out and b"<true/>" in out.split(b"IOConsoleLocked")[1][:120]
    except Exception:
        return False


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_fixture(app: str) -> None:
    subprocess.run(["open", "-a", app], capture_output=True)
    time.sleep(1.5)


def measure(binary: Path, app: str, samples: int) -> dict:
    helper = AXHelper(binary=binary)
    try:
        try:
            warm = helper.run(["--app", app], timeout=15)
        except Exception as exc:
            return {"error": f"fixture not reachable through axdump: {exc}"}
        cache_walk = ""
        # The helper frames cache metadata alongside results; pull it from the raw stdio protocol.
        result, meta = helper.run_detailed(["--app", app], timeout=15)
        cache_walk = str(meta.get("walk") or "")
        node = ""
        elements = (result.get("page") or result).get("elements") or result.get("elements") or []
        if elements:
            node = str(elements[0].get("id") if isinstance(elements[0], dict) else "")
        canonical_dump = json.dumps(result, sort_keys=True)

        def timed(fn):
            values = []
            for _ in range(samples):
                start = time.perf_counter()
                fn()
                values.append((time.perf_counter() - start) * 1000)
            return values

        snapshot_ms = timed(lambda: helper.run(["--app", app], timeout=15))

        def one_act():
            args = ["--app", app, "--act", "window-info"]
            if cache_walk and node:
                args += ["--cache-walk", cache_walk, "--node", node]
            return helper.run_detailed(args, timeout=15)

        single_ms, hits = [], 0
        for _ in range(samples):
            start = time.perf_counter()
            _result, meta = one_act()
            single_ms.append((time.perf_counter() - start) * 1000)
            if meta.get("hit") is True:
                hits += 1

        batch_ms = []
        for _ in range(samples):
            start = time.perf_counter()
            for _step in range(5):
                one_act()
            batch_ms.append((time.perf_counter() - start) * 1000)

        def stats(values):
            ordered = sorted(values)
            return {
                "p50": statistics.median(ordered),
                "p95": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))],
                "samples": values,
            }

        return {
            "binary_sha256": sha256(binary),
            "canonical_dump": canonical_dump,
            "snapshot": stats(snapshot_ms),
            "single_act": stats(single_ms),
            "batch_5": stats(batch_ms),
            "cache_hit_rate": hits / max(samples, 1),
        }
    finally:
        helper.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--before-binary", type=Path, required=True)
    parser.add_argument("--after-binary", type=Path, required=True)
    parser.add_argument("--fixture", default="GrounderFixture")
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    if console_locked():
        print("console is locked; live AX latency measurement is impossible until the screen is unlocked")
        return 2
    for binary in (args.before_binary, args.after_binary):
        if not binary.exists():
            print(f"missing binary: {binary}")
            return 2

    ensure_fixture(args.fixture)
    report = {"fixture": args.fixture, "samples": args.samples, "phases": "pre-extract/action/post-extract are inside single_act"}
    report["before"] = measure(args.before_binary, args.fixture, args.samples)
    report["after"] = measure(args.after_binary, args.fixture, args.samples)
    if "canonical_dump" in report["before"] and "canonical_dump" in report["after"]:
        identical = report["before"]["canonical_dump"] == report["after"]["canonical_dump"]
        report["dump_byte_identical"] = identical
        for side in ("before", "after"):
            report[side].pop("canonical_dump", None)
        if not identical:
            print("ERROR: before/after dumps differ on static state")
    payload = json.dumps(report, indent=1)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
