"""A fake app client for the engine daemon: one full spoken session through ``grounder-voice serve`` on a VM target.

    python tools/voice_engine_check.py --target mac-vm --say "make a note that says buy fresh bread"
    python tools/voice_engine_check.py --target win-vm --say "what's the weather in Lisbon"
    python tools/voice_engine_check.py --target win-vm --clip runs/voice/clips/x.wav

The request is synthesized to a 16 kHz WAV with macOS ``say -o`` (nothing is played, no microphone is opened) or
given as a clip. The daemon is started with ``--audio <clip>`` and ``--no-local`` (this host's desktop is never a
target), reuses the shared E4B server when it is healthy (``--reuse-llama``, default http://127.0.0.1:8091; it is never
stopped) and otherwise starts its own llama-server on a free port and stops it on shutdown. The client then checks
the protocol's session order:

    hello -> state idle -> listen{on} -> state listening -> partial -> turn -> plan -> step ... -> done -> shutdown

and prints one JSON line with the outcome, the events seen and the timings. Exit 0 when every protocol check passed
(the request's own outcome is reported, and ``--want-verified`` also requires done.verified). The VM lock is taken
by the daemon's relay (tools/vm_mcp.py --session) and released when the daemon shuts down.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VOICE = REPO / "planner" / ".venv" / "bin" / "grounder-voice"


def synth(text: str, out: Path) -> Path:
    subprocess.run(["say", "-o", str(out), "--data-format=LEI16@16000", text], check=True, timeout=60)
    return out


async def drive(url: str, token: str, args: argparse.Namespace, t0: float, seen: list[dict], checks: dict[str, bool],
                out: dict) -> None:
    """The app's side of one session on a started daemon: wait for idle and the target, listen, check the order."""
    from websockets.asyncio.client import connect

    ws = await connect(url, additional_headers={"Authorization": f"Bearer {token}"},
                       max_size=1 << 22)

    async def until(pred, timeout: float) -> dict:
        async def go() -> dict:
            while True:
                msg = json.loads(await ws.recv())
                msg["_t"] = round(time.monotonic() - t0, 3)
                seen.append(msg)
                if msg["type"] == "setup" and msg.get("status") in ("failed",):
                    print(f"  setup {msg}", file=sys.stderr)
                if pred(msg):
                    return msg
        return await asyncio.wait_for(go(), timeout)

    hello = await until(lambda m: True, 30)
    checks["hello_first"] = hello["type"] == "hello" and hello.get("protocol") == 1
    await until(lambda m: m["type"] == "state" and m["phase"] in ("idle", "error"), args.start_timeout)
    checks["started"] = seen[-1]["phase"] == "idle"
    if not checks["started"]:
        out["error"] = seen[-1].get("detail")
        return
    out["startup_s"] = seen[-1]["_t"]
    await until(lambda m: m["type"] == "setup" and m.get("item") == "target" and m.get("status") in ("ok", "failed", "busy"),
                args.start_timeout)
    checks["target_connected"] = seen[-1]["status"] in ("ok", "busy")  # busy: each request takes the VM lock itself
    listen_at = time.monotonic() - t0
    await ws.send(json.dumps({"type": "listen", "on": True}))
    done = await until(lambda m: m["type"] in ("done", "ask"), args.max_seconds + 60)
    kinds = [m["type"] for m in seen]
    after = kinds[kinds.index("state", kinds.index("hello") + 1):]
    phases = [m["phase"] for m in seen if m["type"] == "state"]
    checks["listening"] = "listening" in phases
    checks["partial"] = "partial" in kinds
    checks["turn"] = "turn" in kinds
    checks["plan"] = "plan" in kinds
    checks["steps"] = any(m["type"] == "step" and m["status"] in ("done", "failed") for m in seen)
    checks["done"] = done["type"] == "done"
    order = [k for k in kinds if k in ("partial", "turn", "plan", "step", "done")]
    checks["order"] = bool(order) and order.index("turn") < order.index("plan") < order.index("done") \
        if {"turn", "plan", "done"} <= set(order) else False
    checks["levels"] = "level" in kinds
    if args.want_verified:
        checks["verified"] = bool(done.get("verified"))
    turn = next((m for m in seen if m["type"] == "turn"), {})
    first_step = next((m for m in seen if m["type"] == "step"), {})
    out.update({
        "heard": turn.get("text"), "outcome": done.get("outcome", done["type"]), "summary": done.get("summary"),
        "answer": done.get("answer"), "verified": done.get("verified"),
        "plan": [s["label"] for s in next((m for m in seen if m["type"] == "plan"), {}).get("steps", [])],
        "steps": [(m["id"], m["status"], (m.get("evidence") or "")[:80]) for m in seen if m["type"] == "step"],
        "turn_after_listen_s": round(turn.get("_t", 0) - listen_at, 2) if turn else None,
        "first_step_after_turn_s": round(first_step.get("_t", 0) - turn.get("_t", 0), 2) if first_step and turn else None,
        "done_after_turn_s": round(done["_t"] - turn.get("_t", 0), 2) if turn else None,
        "phases": phases, "llm": next((m for m in seen if m.get("item") == "llm" and m.get("status") == "ok"), {}),
    })
    await ws.send(json.dumps({"type": "shutdown"}))
    try:
        await asyncio.wait_for(ws.recv(), 10)
    except Exception:
        pass
    del after


async def session(args: argparse.Namespace, clip: Path, state: Path) -> dict:
    log = open(state / "daemon.log", "ab")
    argv = [args.engine or str(VOICE), "serve", "--target", args.target, "--audio", str(clip), "--no-local", "--state-dir", str(state),
            "--reuse-llama", args.reuse_llama, "--max-seconds", str(args.max_seconds)]
    if args.data_dir:
        argv += ["--data-dir", args.data_dir]
    if args.model:
        argv += ["--model", args.model]
    env = {**os.environ, "GROUNDER_VOICE_REPO": str(REPO)}  # a packaged engine finds tools/vm_mcp.py here
    proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
    t0 = time.monotonic()
    seen: list[dict] = []
    checks: dict[str, bool] = {}
    out: dict = {"target": args.target, "clip": str(clip), "engine": argv[0]}
    try:
        file = state / "engine.json"
        while not file.exists():
            if proc.poll() is not None:
                raise SystemExit(f"daemon exited {proc.returncode}; see {state / 'daemon.log'}")
            await asyncio.sleep(0.2)
        info = json.loads(file.read_text())
        checks["engine_file_0600"] = (file.stat().st_mode & 0o777) == 0o600
        await drive(f"ws://127.0.0.1:{info['port']}/", info["token"], args, t0, seen, checks, out)
    finally:
        try:
            proc.wait(60)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(20)
        out["daemon_exit"] = proc.returncode
        out["checks"] = checks
        out["events"] = {k: sum(1 for m in seen if m["type"] == k) for k in sorted({m["type"] for m in seen})}
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", choices=("mac-vm", "win-vm"), required=True)
    p.add_argument("--say", default="", help="the request, synthesized with say -o (never played)")
    p.add_argument("--clip", default="", help="a 16 kHz mono WAV instead of --say")
    p.add_argument("--reuse-llama", default="http://127.0.0.1:8091")
    p.add_argument("--data-dir", default=str(REPO / "runs" / "voice-engine" / "data"))
    p.add_argument("--model", default="")
    p.add_argument("--max-seconds", type=float, default=150.0)
    p.add_argument("--start-timeout", type=float, default=900.0, help="includes waiting for the VM lock")
    p.add_argument("--want-verified", action="store_true")
    p.add_argument("--out", default="", help="append the JSON line here too")
    p.add_argument("--engine", default="", help="the engine executable (e.g. the packaged grounder-engine); "
                                               "default: planner/.venv/bin/grounder-voice")
    args = p.parse_args(argv)
    if not (args.say or args.clip):
        p.error("--say or --clip")
    state = Path(tempfile.mkdtemp(prefix="voice-engine-check-"))
    clip = Path(args.clip) if args.clip else synth(args.say, state / "request.wav")
    out = asyncio.run(session(args, clip, state))
    out["state_dir"] = str(state)
    line = json.dumps(out, ensure_ascii=False)
    print(line)
    if args.out:
        with open(args.out, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    checks = out.get("checks") or {}
    return 0 if checks and all(checks.values()) and out.get("daemon_exit") == 0 else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    raise SystemExit(main())
