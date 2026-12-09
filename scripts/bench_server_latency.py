"""Serial before/after latency benchmark for the tiny-grounder MCP server.

The benchmark uses the live read-only WebArena shop frontend. It never writes to the shop: the only
actions type into the visible search control and click the read-only descending-sort link.
A baseline implementation can come from a git ref (archived to a temporary directory) or from an explicit command prefix.

Typical use:
    uv run --isolated --locked python scripts/bench_server_latency.py --samples 20 --baseline-ref main
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = Path(__file__).resolve().parents[1]
SHOP_HOME = "http://localhost:7770/"
CATEGORIES = (
    "Video Games",
    "Clothing, Shoes & Jewelry",
    "Beauty & Personal Care",
    "Sports & Outdoors",
    "Home & Kitchen",
    "Office Products",
    "Tools & Home Improvement",
    "Health & Household",
    "Patio, Lawn & Garden",
    "Electronics",
    "Cell Phones & Accessories",
    "Grocery & Gourmet Food",
)
SORT_CATEGORY_URLS = (
    "http://localhost:7770/video-games/xbox-one.html",
    "http://localhost:7770/video-games/xbox-one/accessories.html",
    "http://localhost:7770/video-games/pc.html",
    "http://localhost:7770/video-games/pc/accessories.html",
    "http://localhost:7770/video-games/pc/virtual-reality.html",
    "http://localhost:7770/video-games/legacy-systems/xbox-systems.html",
    "http://localhost:7770/video-games/legacy-systems/playstation-systems.html",
    "http://localhost:7770/video-games/legacy-systems/nintendo-systems.html",
    "http://localhost:7770/video-games/playstation-4.html",
    "http://localhost:7770/video-games/playstation-4/accessories.html",
    "http://localhost:7770/video-games/nintendo-switch.html",
)
TOOLS = ("snapshot", "open_path", "repeated_open", "act_inplace", "act_nav", "read_rows", "sorted_read_rows")
STANDARD_SERVER_ARGS = (
    "--no-desktop",
    "--goal-context", "off",
    "--answer-format", "off",
)


@dataclass
class ArmResult:
    name: str
    samples: dict[str, list[float]] = field(default_factory=lambda: {tool: [] for tool in TOOLS})
    startup_ms: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    chars: dict[str, list[int]] = field(default_factory=lambda: {tool: [] for tool in TOOLS})

    def add(self, tool: str, elapsed_ms: float, text: str) -> None:
        self.samples[tool].append(elapsed_ms)
        self.chars[tool].append(len(text))


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def summary(values: list[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "mean": statistics.fmean(values) if values else float("nan"),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
        "min": min(values) if values else float("nan"),
        "max": max(values) if values else float("nan"),
    }


def payload_text(result: Any) -> str:
    texts = [part.text for part in result.content if getattr(part, "type", "") == "text"]
    if len(texts) != 1:
        raise RuntimeError(f"expected one text result, got {len(texts)}")
    return texts[0]


def payload_json(text: str) -> dict[str, Any]:
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise RuntimeError("tool result was not a JSON object")
    return payload


class BenchServer:
    def __init__(self, command: list[str], *, cwd: Path, env: dict[str, str]):
        self.command = command
        self.cwd = cwd
        self.env = env
        self._stdio_cm = None
        self._session_cm = None
        self.session: ClientSession | None = None

    async def start(self) -> float:
        started = time.perf_counter()
        params = StdioServerParameters(
            command=self.command[0],
            args=self.command[1:],
            cwd=str(self.cwd),
            env=self.env,
        )
        self._stdio_cm = stdio_client(params)
        streams = await self._stdio_cm.__aenter__()
        self._session_cm = ClientSession(*streams)
        self.session = await self._session_cm.__aenter__()
        await self.session.initialize()
        return (time.perf_counter() - started) * 1000

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
        if self.session is None:
            raise RuntimeError("server is not started")
        started = time.perf_counter()
        result = await self.session.call_tool(name, arguments)
        elapsed = (time.perf_counter() - started) * 1000
        text = payload_text(result)
        return elapsed, text, payload_json(text)

    async def close(self) -> None:
        if self._session_cm is not None:
            await self._session_cm.__aexit__(None, None, None)
        if self._stdio_cm is not None:
            await self._stdio_cm.__aexit__(None, None, None)


def base_env(pythonpath: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if pythonpath is not None:
        env["PYTHONPATH"] = str(pythonpath) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def command_from_prefix(prefix: str) -> list[str]:
    parts = shlex.split(prefix)
    if not parts:
        raise ValueError("command prefix is empty")
    return [part.format(sys=sys, python=sys.executable) for part in parts]


def default_command() -> list[str]:
    return [sys.executable, "-m", "grounder_tool.server.mcp_app"]


def archive_ref(ref: str, destination: Path) -> None:
    archive = subprocess.run(
        ["git", "archive", "--format=tar", ref],
        cwd=REPO,
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    with tarfile.open(fileobj=__import__("io").BytesIO(archive), mode="r:") as tar:
        tar.extractall(destination, filter="data")


@dataclass
class Arm:
    name: str
    command: list[str]
    cwd: Path
    env: dict[str, str]

    def server_command(self, *, startup_url: str = "") -> list[str]:
        command = [*self.command, *STANDARD_SERVER_ARGS]
        if startup_url:
            command.extend(["--start-url", startup_url])
        return command


def find_ref(payload: dict[str, Any], label: str) -> str:
    wanted = label.casefold()

    def walk(value: Any) -> str:
        if isinstance(value, dict):
            if str(value.get("label", "")).casefold() == wanted and value.get("ref"):
                return str(value["ref"])
            for child in value.values():
                found = walk(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = walk(child)
                if found:
                    return found
        return ""

    found = walk(payload)
    if not found:
        raise RuntimeError(f"payload had no {label!r} ref")
    return found


def collection_name(open_payload: dict[str, Any]) -> str:
    collection = (open_payload.get("data") or {}).get("collection") or {}
    name = collection.get("name") or collection.get("handle")
    if not name:
        raise RuntimeError("open receipt did not expose a collection")
    return str(name)


async def warm_up(server: BenchServer) -> None:
    _elapsed, _text, opened = await server.call("open", {"destination": SHOP_HOME, "detail": "compact"})
    if "error" in opened:
        raise RuntimeError(f"warm-up open failed: {opened['error']}")
    _elapsed, _text, snap = await server.call("snapshot", {"budget": 8000})
    if "error" in snap:
        raise RuntimeError(f"warm-up snapshot failed: {snap['error']}")


async def run_startup_samples(arm: Arm, count: int, result: ArmResult, startup_url: str) -> None:
    async def start_and_drain(server: BenchServer) -> float:
        started = time.perf_counter()
        await server.start()
        if startup_url:
            try:
                await server.call("snapshot", {"budget": 8000})
            except Exception:
                pass
        return (time.perf_counter() - started) * 1000

    primer = BenchServer(arm.server_command(startup_url=startup_url), cwd=arm.cwd, env=arm.env)
    try:
        await start_and_drain(primer)
    finally:
        await primer.close()
    for _ in range(count):
        server = BenchServer(arm.server_command(startup_url=startup_url), cwd=arm.cwd, env=arm.env)
        try:
            result.startup_ms.append(await start_and_drain(server))
        finally:
            await server.close()


async def run_iteration(server: BenchServer, index: int, result: ArmResult) -> None:
    """Run one measured sequence atomically: a late failure discards the partial iteration."""
    destination = CATEGORIES[index % len(CATEGORIES)]
    measured: list[tuple[str, float, str]] = []

    elapsed, text, opened = await server.call("open", {"destination": destination, "detail": "compact"})
    if "error" in opened:
        raise RuntimeError(f"open {destination!r} failed: {opened['error']}")
    if (opened.get("data") or {}).get("status") != "arrived":
        raise RuntimeError(f"open {destination!r} did not arrive: {opened.get('data')}")
    measured.append(("open_path", elapsed, text))

    open_data = opened.get("data") or {}
    current_url = str(open_data.get("url") or ((open_data.get("identity") or {}).get("url")) or "")
    if not current_url:
        raise RuntimeError(f"open {destination!r} did not expose its final URL")
    elapsed, text, repeated = await server.call("open", {"destination": current_url, "detail": "compact"})
    if "error" in repeated:
        raise RuntimeError(f"repeated open failed: {repeated['error']}")
    if (repeated.get("data") or {}).get("status") != "arrived":
        raise RuntimeError(f"repeated open did not arrive: {repeated.get('data')}")
    measured.append(("repeated_open", elapsed, text))

    elapsed, text, snap = await server.call("snapshot", {"budget": 8000})
    if "error" in snap:
        raise RuntimeError(f"snapshot failed: {snap['error']}")
    measured.append(("snapshot", elapsed, text))

    search_ref = find_ref(snap, "Search")
    elapsed, text, acted = await server.call("act", {"action": {"op": "type", "ref": search_ref, "text": "mario", "replace": True, "submit": False}, "detail": "compact"})
    if "error" in acted:
        raise RuntimeError(f"in-place act failed: {acted['error']}")
    if "product_list_" in str((acted.get("data") or {}).get("url", "")):
        raise RuntimeError(f"in-place act navigated unexpectedly: {acted.get('data')}")
    measured.append(("act_inplace", elapsed, text))

    descending_ref = find_ref(snap, "Set Descending Direction")
    elapsed, text, acted = await server.call("act", {"action": {"op": "click", "ref": descending_ref}, "detail": "compact"})
    if "error" in acted:
        raise RuntimeError(f"navigating act failed: {acted['error']}")
    if "product_list_dir=desc" not in str((acted.get("data") or {}).get("url", "")):
        raise RuntimeError(f"navigating act did not reach the descending page: {acted.get('data')}")
    measured.append(("act_nav", elapsed, text))

    collection = collection_name(opened)
    arguments = {"collection": collection, "columns": ["Title", "Price"], "limit": 2, "scope": "visible", "detail": "compact"}
    elapsed, text, rows = await server.call("read_rows", arguments)
    if "error" in rows:
        raise RuntimeError(f"read_rows failed: {rows['error']}")
    measured.append(("read_rows", elapsed, text))

    sorted_url = SORT_CATEGORY_URLS[index % len(SORT_CATEGORY_URLS)]
    _open_elapsed, _open_text, sorted_open = await server.call("open", {"destination": sorted_url, "detail": "compact"})
    if "error" in sorted_open:
        raise RuntimeError(f"sorted-category open failed: {sorted_open['error']}")
    sorted_collection = collection_name(sorted_open)
    sorted_arguments = {
        "collection": sorted_collection,
        "columns": ["Title", "Price"],
        "sort": [{"field": "Price", "direction": "desc"}],
        "limit": 1,
        "detail": "compact",
    }
    elapsed, text, sorted_rows = await server.call("read_rows", sorted_arguments)
    if "error" in sorted_rows:
        raise RuntimeError(f"sorted read_rows failed: {sorted_rows['error']}")
    sorted_data = sorted_rows.get("data") or {}
    if not (sorted_data.get("rows") or []):
        raise RuntimeError(f"sorted read_rows returned no rows: {sorted_data}")
    measured.append(("sorted_read_rows", elapsed, text))

    for tool, elapsed, text in measured:
        result.add(tool, elapsed, text)


async def reset_after_error(server: BenchServer) -> None:
    try:
        await server.call("open", {"destination": SHOP_HOME, "detail": "compact"})
    except Exception:
        pass


async def run_sequences_interleaved(baseline: Arm, candidate: Arm, samples: int, baseline_result: ArmResult, candidate_result: ArmResult) -> None:
    """Measure one arm at a time so the live shop never serves concurrent benchmark browsers."""

    async def run_arm(arm: Arm, result: ArmResult) -> None:
        server = BenchServer(arm.server_command(), cwd=arm.cwd, env=arm.env)
        errors = 0
        try:
            await server.start()
            await warm_up(server)
            while len(result.samples["sorted_read_rows"]) < samples and errors < samples * 2:
                completed = len(result.samples["sorted_read_rows"])
                try:
                    await run_iteration(server, completed, result)
                except Exception as exc:
                    result.errors.append(f"{type(exc).__name__}: {exc}")
                    errors += 1
                    await reset_after_error(server)
        finally:
            await server.close()

    await run_arm(baseline, baseline_result)
    await run_arm(candidate, candidate_result)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20, help="measured sequence iterations per arm (default 20)")
    parser.add_argument("--startup-samples", type=int, default=5, help="fresh MCP startup measurements per arm (default 5)")
    parser.add_argument("--startup-url", default=SHOP_HOME, help="start-url used during startup measurement (default shop home; empty disables)")
    parser.add_argument("--baseline-ref", default="main", help="git ref to archive and benchmark as baseline (default main; empty disables)")
    parser.add_argument("--baseline-cmd", default="", help="baseline command prefix; use {python} for this interpreter")
    parser.add_argument("--candidate-cmd", default="", help="candidate command prefix; use {python} for this interpreter")
    parser.add_argument("--out", default="", help="optional JSON output path")
    return parser


def result_json(result: ArmResult) -> dict[str, Any]:
    return {
        "name": result.name,
        "startup_ms": summary(result.startup_ms),
        "tools": {tool: summary(values) for tool, values in result.samples.items()},
        "chars": {tool: summary(values) for tool, values in result.chars.items()},
        "errors": result.errors,
        "composite": {
            "real_path_ms": sum(percentile(result.samples[tool], 0.5) for tool in ("open_path", "act_inplace", "act_nav")),
            "startup_plus_real_path_ms": percentile(result.startup_ms, 0.5) + sum(percentile(result.samples[tool], 0.5) for tool in ("open_path", "act_inplace", "act_nav")),
            "full_sequence_ms": sum(percentile(result.samples[tool], 0.5) for tool in TOOLS),
        },
        "raw": {"startup_ms": result.startup_ms, "tools": result.samples},
    }


def print_comparison(baseline: ArmResult, candidate: ArmResult) -> None:
    print("\n| metric | baseline p50 | candidate p50 | Δ p50 | baseline p95 | candidate p95 |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    rows = [("startup", baseline.startup_ms, candidate.startup_ms)]
    rows.extend((tool, baseline.samples[tool], candidate.samples[tool]) for tool in TOOLS)
    for name, before, after in rows:
        b50, c50 = percentile(before, 0.5), percentile(after, 0.5)
        delta = (c50 - b50) / b50 * 100 if b50 == b50 and b50 else float("nan")
        print(f"| {name} | {b50:.0f} ms | {c50:.0f} ms | {delta:+.0f}% | {percentile(before, 0.95):.0f} ms | {percentile(after, 0.95):.0f} ms |")
    bcomp = sum(percentile(baseline.samples[tool], 0.5) for tool in ("open_path", "act_inplace", "act_nav"))
    ccomp = sum(percentile(candidate.samples[tool], 0.5) for tool in ("open_path", "act_inplace", "act_nav"))
    print(f"| real-path composite | {bcomp:.0f} ms | {ccomp:.0f} ms | {(ccomp - bcomp) / bcomp * 100:+.0f}% |  |  |")
    bstart, cstart = percentile(baseline.startup_ms, 0.5), percentile(candidate.startup_ms, 0.5)
    print(f"| startup + real-path composite | {bstart + bcomp:.0f} ms | {cstart + ccomp:.0f} ms | {((cstart + ccomp) - (bstart + bcomp)) / (bstart + bcomp) * 100:+.0f}% |  |  |")
    for result in (baseline, candidate):
        if result.errors:
            print(f"\n{result.name} errors:")
            for error in result.errors:
                print(f"- {error}")


async def amain(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.samples < 1 or args.startup_samples < 1:
        raise SystemExit("--samples and --startup-samples must be positive")

    with tempfile.TemporaryDirectory(prefix="tg-latency-baseline-") as baseline_tmp:
        if args.baseline_cmd:
            baseline = Arm("baseline", command_from_prefix(args.baseline_cmd), REPO, base_env())
        elif args.baseline_ref:
            root = Path(baseline_tmp) / "src"
            root.mkdir()
            archive_ref(args.baseline_ref, root)
            baseline = Arm("baseline", default_command(), root, base_env(root))
        else:
            raise SystemExit("pass --baseline-ref or --baseline-cmd")
        candidate = Arm(
            "candidate",
            command_from_prefix(args.candidate_cmd) if args.candidate_cmd else default_command(),
            REPO,
            base_env(REPO),
        )

        baseline_result = ArmResult(baseline.name)
        candidate_result = ArmResult(candidate.name)
        for arm, result in ((baseline, baseline_result), (candidate, candidate_result)):
            try:
                await run_startup_samples(arm, args.startup_samples, result, args.startup_url)
            except Exception as exc:
                result.errors.append(f"{type(exc).__name__}: {exc}")
        if not baseline_result.errors and not candidate_result.errors:
            await run_sequences_interleaved(baseline, candidate, args.samples, baseline_result, candidate_result)

    print_comparison(baseline_result, candidate_result)
    output = {"baseline": result_json(baseline_result), "candidate": result_json(candidate_result)}
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
        print(f"\nwrote {path}")
    incomplete = any(len(result.samples[tool]) < args.samples for result in (baseline_result, candidate_result) for tool in TOOLS)
    return 1 if incomplete else 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    raise SystemExit(main())
