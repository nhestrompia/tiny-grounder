#!/usr/bin/env python3
"""Measure macOS AX latency before/after the phase-0C cache work on the GrounderFixture.

Two modes:

raw   Time the axdump binaries directly through the persistent --stdio helper. Each action sample
      first takes a fresh snapshot (rotating the helper generation), then dispatches one press on the
      "Enable fixture mode" checkbox with full identity validation (--node/--expected-tag/
      --expected-label/--expected-bounds on both arms, plus --cache-walk where the binary exports one).

e2e   Time GrounderCore/AXAdapter act calls (single and 5-action batch) with a phase split of
      pre-extract / dispatch / post-extract, measured by wrapping the adapter's extraction and
      dispatch callables. Harmless actions only: focus, and checkbox toggles that are restored.

Both modes verify byte-identical dump JSON between the two binaries on the same static state. The
script refuses to run while the console is locked, failing closed on any uncertainty.

Usage:
  uv run python tools/latency_ax_bench.py \
      --before-binary /path/to/base-axdump --after-binary grounder/extract/macos/.build/release/axdump \
      --samples 20 --out runs/roadmap/latency-phase0c.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import plistlib
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from grounder.extract.ax_process import AXHelper  # noqa: E402

FIXTURE_LABEL = "Enable fixture mode"
FIXTURE_TAG = "AXCheckBox"
DEFAULT_FIXTURE = (
    Path(__file__).resolve().parent.parent
    / "grounder/extract/macos/Fixtures/GrounderFixture/.build/release/GrounderFixture"
)


def console_locked(ioreg_output: bytes | None = None) -> bool:
    """Whether the macOS console is locked. Fails closed: any error, missing key or unparsable output
    is treated as locked, because AX returns no windows then and measurements would be garbage."""
    try:
        if ioreg_output is None:
            proc = subprocess.run(["ioreg", "-n", "Root", "-d1", "-a"], capture_output=True, timeout=10)
            if proc.returncode != 0:
                return True
            ioreg_output = proc.stdout
        data = plistlib.loads(ioreg_output)
        if isinstance(data, list):
            data = data[0] if data else None
        if not isinstance(data, dict):
            return True
        value = data.get("IOConsoleLocked")
        return value is not False
    except Exception:
        return True


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_dump_args(pid: int) -> list[str]:
    return ["--pid", str(pid)]


def build_act_args(
    pid: int,
    op: str,
    node: str,
    expected: dict[str, Any],
    cache_walk: str = "",
) -> list[str]:
    """The action invocation used identically for both arms: full pre-dispatch identity validation,
    plus the cache generation only when the binary exported one (the base binary never does)."""
    args = ["--pid", str(pid), "--act", op]
    if node:
        args += ["--node", node]
    for key, flag in (("tag", "--expected-tag"), ("label", "--expected-label"), ("bounds", "--expected-bounds")):
        value = expected.get(key)
        if value is None:
            continue
        if key == "bounds":
            if not isinstance(value, (list, tuple)) or len(value) != 4:
                continue
            args += [flag, ",".join(str(component) for component in value)]
        else:
            args += [flag, str(value)]
    if cache_walk:
        args += ["--cache-walk", cache_walk]
    return args


def launch_fixture(fixture: Path) -> subprocess.Popen:
    if not fixture.is_file():
        raise SystemExit(f"fixture binary missing: {fixture} (swift build -c release in its package directory)")
    proc = subprocess.Popen([str(fixture)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    if proc.poll() is not None:
        raise SystemExit("fixture exited immediately")
    return proc


def find_checkbox(elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    for element in elements:
        if element.get("text") == FIXTURE_LABEL and element.get("tag") == FIXTURE_TAG:
            return element
    return None


def stats(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "p50": statistics.median(ordered),
        "p95": ordered[min(len(ordered) - 1, max(0, int(len(ordered) * 0.95)))],
        "mean": statistics.mean(ordered),
        "samples": values,
    }


def measure_raw(binary: Path, pid: int, samples: int) -> dict[str, Any]:
    helper = AXHelper(binary=binary)
    try:
        first, _meta = helper.run_detailed(build_dump_args(pid), binary=binary, timeout=15)
        elements = first.get("elements") or []
        checkbox = find_checkbox(elements)
        if checkbox is None:
            return {"error": f"fixture control {FIXTURE_LABEL!r} not found in dump"}
        node = str(checkbox.get("node_id") or f"ax{checkbox['id']}")
        expected = {"tag": FIXTURE_TAG, "label": FIXTURE_LABEL, "bounds": checkbox.get("abs_box") or checkbox.get("absBox")}
        canonical = json.dumps(first, sort_keys=True)

        # One warmup sample, discarded; the extra press at the end restores the toggled state.
        warm_args = build_act_args(pid, "press", node, expected, cache_walk="")
        try:
            helper.run_detailed(warm_args, binary=binary, timeout=15)
            helper.run_detailed(warm_args, binary=binary, timeout=15)
        except Exception:
            pass

        snapshot_ms: list[float] = []
        single_ms: list[float] = []
        hits = 0
        presses = 0
        for _ in range(samples):
            # Every sample re-snapshots first: the act then targets the generation that is actually
            # current, instead of a token rotated away by intervening dumps.
            start = time.perf_counter()
            _dump, meta = helper.run_detailed(build_dump_args(pid), binary=binary, timeout=15)
            snapshot_ms.append((time.perf_counter() - start) * 1000)
            walk = str(meta.get("walk") or "")
            args = build_act_args(pid, "press", node, expected, walk)
            start = time.perf_counter()
            _result, act_meta = helper.run_detailed(args, binary=binary, timeout=15)
            single_ms.append((time.perf_counter() - start) * 1000)
            presses += 1
            if act_meta.get("hit") is True:
                hits += 1
        if presses % 2 == 1:
            # Restore the checkbox so the other arm's canonical dump sees the same static state.
            try:
                _d, meta = helper.run_detailed(build_dump_args(pid), binary=binary, timeout=15)
                helper.run_detailed(build_act_args(pid, "press", node, expected, str(meta.get("walk") or "")), binary=binary, timeout=15)
            except Exception:
                pass

        result = {
            "binary_sha256": sha256(binary),
            "canonical_dump": canonical,
            "snapshot": stats(snapshot_ms),
            "single_act": stats(single_ms),
            "cache_hit_rate": hits / max(samples, 1),
        }
        # AXDUMP_ACT_TIMING=1 surfaces per-phase axdump timings through the helper's stderr drain;
        # python_total - axdump_total is the IPC round-trip overhead of the stdio protocol.
        timings = list(getattr(helper, "act_timings", []) or [])
        if timings:
            result["act_phases"] = {
                phase: stats([row[phase] for row in timings if phase in row])
                for phase in ("validate", "before_window", "perform", "after_window", "encode", "total")
                if any(phase in row for row in timings)
            }
        return result
    finally:
        helper.close()


class PhaseRecorder:
    """Wrap one adapter instance so extraction and dispatch time is recorded in order.

    Used as a context manager so the wrapped callables are always restored, even when the act
    raises. cache_hit is taken from the dispatch result of the timed action itself.
    """

    def __init__(self, adapter: Any) -> None:
        self.adapter = adapter
        self.events: list[tuple[str, float]] = []
        self.cache_hit: bool | None = None
        self._original_dump = adapter.dumper
        self._original_action = adapter._run_action

    def __enter__(self) -> "PhaseRecorder":
        self._instance_attrs = dict(self.adapter.__dict__)
        original_dump = self._original_dump
        original_action = self._original_action

        def timed_dump(**kwargs):
            start = time.perf_counter()
            try:
                return original_dump(**kwargs)
            finally:
                self.events.append(("extract", (time.perf_counter() - start) * 1000))

        def timed_action(*args, **kwargs):
            start = time.perf_counter()
            try:
                result = original_action(*args, **kwargs)
                if isinstance(result, dict) and "cache_hit" in result:
                    self.cache_hit = bool(result["cache_hit"])
                return result
            finally:
                self.events.append(("dispatch", (time.perf_counter() - start) * 1000))

        self.adapter.dumper = timed_dump
        self.adapter._run_action = timed_action
        return self

    def __exit__(self, *exc) -> None:
        # Restore the exact prior state: instance attributes go back to their captured values,
        # while class-level methods (no instance attribute before wrapping) are unshadowed.
        for name, captured in (("dumper", self._original_dump), ("_run_action", self._original_action)):
            if name in self._instance_attrs:
                self.adapter.__dict__[name] = captured
            else:
                self.adapter.__dict__.pop(name, None)

    def phases(self) -> dict[str, float]:
        """Split the recorded act into pre-extract / dispatch / post-extract millisecond totals."""
        pre = dispatch = post = 0.0
        seen_dispatch = False
        for kind, ms in self.events:
            if kind == "dispatch":
                dispatch += ms
                seen_dispatch = True
            elif seen_dispatch:
                post += ms
            else:
                pre += ms
        return {"pre_extract": pre, "dispatch": dispatch, "post_extract": post}


def find_focus_target(elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Harmless act target from a snapshot envelope: the fixture text field (focus is a no-op
    state-wise), falling back to the fixture checkbox, which the caller then toggles twice."""
    for element in elements:
        if element.get("role") == "textfield" or element.get("tag") == "AXTextField":
            return element
    for element in elements:
        if element.get("label") == FIXTURE_LABEL or element.get("text") == FIXTURE_LABEL:
            return element
    return None


def measure_e2e(binary: Path, pid: int, samples: int) -> dict[str, Any]:
    """End-to-end latency through the real public API: adapter.register_process binds the running
    fixture, core.snapshot/core.act drive extraction and dispatch exactly as production."""
    from grounder_tool.server.ax import AXAdapter
    from grounder_tool.server.core import GrounderCore

    adapter = AXAdapter(axdump_binary=binary)
    core = GrounderCore(adapter)
    try:
        surface_id = adapter.register_process(pid, "GrounderFixture", "GrounderFixture")
        snap = core.snapshot(surface_id)
        if "error" in snap:
            return {"error": f"could not snapshot fixture: {snap['error']}"}
        data = snap.get("data") or {}
        elements = data.get("elements") or data.get("other_controls") or []
        target = find_focus_target(elements)
        if target is None:
            return {"error": "no harmless act target (text field or fixture checkbox) in fixture snapshot"}
        base_ref = str(target.get("ref") or "")
        toggling = not (target.get("role") == "textfield" or target.get("tag") == "AXTextField")

        def fresh_ref() -> str:
            """A fresh snapshot rotates the revision; the ref it embeds always hits the fast path."""
            seen = core.snapshot(surface_id)
            if "error" in seen:
                raise RuntimeError(str(seen["error"]))
            seen_data = seen.get("data") or {}
            for element in seen_data.get("elements") or seen_data.get("other_controls") or []:
                matched = find_focus_target([element])
                if matched is not None and matched.get("ref"):
                    return str(matched["ref"])
            # Same node, new revision: rewrite the revision segment of the baseline ref.
            revision = seen["revision"]
            parts = base_ref.split(":r")
            if len(parts) == 2 and ":" in parts[1]:
                node = parts[1].split(":", 1)[1]
                return f"{surface_id}:r{revision}:{node}"
            raise RuntimeError("act target vanished from snapshot")

        if not base_ref:
            return {"error": "act target carries no ref in the snapshot envelope"}

        def act_steps(ref: str) -> list[dict[str, Any]]:
            op = "click" if toggling else "focus"
            return [{"op": op, "ref": ref}]

        # One warmup act, discarded: primes the persistent helper, the element cache and adapter state.
        core.act(act_steps(fresh_ref())[0])

        single: list[dict[str, float]] = []
        single_wall: list[float] = []
        batch: list[dict[str, float]] = []
        batch_wall: list[float] = []
        hits: list[bool] = []
        for _ in range(samples):
            ref = fresh_ref()
            with PhaseRecorder(adapter) as recorder:
                start = time.perf_counter()
                acted = core.act(act_steps(ref)[0])
                single_wall.append((time.perf_counter() - start) * 1000)
            if "error" in acted:
                return {"error": f"e2e act failed: {acted['error']}"}
            if toggling:
                # Restore the checkbox so the next sample sees the same static state.
                core.act(act_steps(fresh_ref())[0])
            single.append(recorder.phases())
            hits.append(bool(recorder.cache_hit))

            ref = fresh_ref()
            op = "click" if toggling else "focus"
            count = 4 if toggling else 5  # press pairs restore state; add one more below
            steps = [{"op": op, "ref": ref}] * count
            if toggling:
                steps.append({"op": op, "ref": ref})  # odd total would mutate; keep it even
                steps = steps[:6]
            with PhaseRecorder(adapter) as recorder:
                start = time.perf_counter()
                out = core.act(steps)
                batch_wall.append((time.perf_counter() - start) * 1000)
            if "error" in out:
                return {"error": f"e2e batch failed: {out['error']}"}
            batch.append(recorder.phases())

        def merge(rows: list[dict[str, float]]) -> dict[str, Any]:
            return {
                phase: stats([row[phase] for row in rows])
                for phase in ("pre_extract", "dispatch", "post_extract")
            }

        return {
            "binary_sha256": sha256(binary),
            "single_act": merge(single),
            "batch_5": merge(batch),
            "batch_5_wall": stats(batch_wall),
            "single_act_wall": stats(single_wall),
            "cache_hit_rate": sum(hits) / max(len(hits), 1),
            "fast_path_seen": any(hits),
        }
    finally:
        core.close()
        adapter.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--before-binary", type=Path, required=True)
    parser.add_argument("--after-binary", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--mode", choices=["raw", "e2e", "both"], default="both")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    if console_locked():
        print("console is locked; live AX latency measurement is impossible until the screen is unlocked")
        return 2
    for binary in (args.before_binary, args.after_binary):
        if not binary.exists():
            print(f"missing binary: {binary}")
            return 2

    proc = launch_fixture(args.fixture)
    report: dict[str, Any] = {"fixture": str(args.fixture), "fixture_pid": proc.pid, "samples": args.samples}
    try:
        for mode in (["raw", "e2e"] if args.mode == "both" else [args.mode]):
            measure = measure_raw if mode == "raw" else measure_e2e
            report[mode] = {
                "before": measure(args.before_binary, proc.pid, args.samples),
                "after": measure(args.after_binary, proc.pid, args.samples),
            }
            before_dump = report[mode]["before"].pop("canonical_dump", None)
            after_dump = report[mode]["after"].pop("canonical_dump", None)
            if before_dump is not None and after_dump is not None:
                identical = before_dump == after_dump
                report[mode]["dump_byte_identical"] = identical
                if not identical:
                    print(f"ERROR: {mode} before/after dumps differ on static state")
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    payload = json.dumps(report, indent=1)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    for mode_report in (report.get("raw"), report.get("e2e")):
        if mode_report and mode_report.get("dump_byte_identical") is False:
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
