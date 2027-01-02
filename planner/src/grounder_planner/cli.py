"""grounder-planner: headless text runner, multi-turn session runner, voice demo and llama-server launcher.

    grounder-planner run --goal "..." --platform web --config configs/stock-e2b.toml --start-url http://...
    grounder-planner converse --session spec.json --config configs/stock-e2b.toml --server-command "..."
    grounder-planner converse --session spec.json --agent scripted:correct --server-command "..."
    grounder-planner voice --audio clips/ --config configs/stock-e2b.toml --server-command "..."
    grounder-planner serve --config configs/stock-e2b.toml --memory-out runs/mem.json
"""
from __future__ import annotations

import argparse
import contextlib
import asyncio
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .client import GrounderClient
from .config import RunConfig, load_config, server_command
from .providers.llamacpp import LlamaCppProvider, llama_server_argv, llama_server_version, wait_healthy
from .compact import CompactSession
from .session import Limits, PlannerSession, RssSampler, Trace
from .platforms import detect_desktop_os, split_platform


def build_provider(cfg: RunConfig, base_url: str = "") -> Any:
    if cfg.runtime.provider.startswith("scripted:evidence"):
        from .providers.evidence import EvidenceProvider

        return EvidenceProvider(cfg.runtime.provider.split(":")[2] if cfg.runtime.provider.count(":") > 1 else "correct")
    if cfg.runtime.provider == "claude-cli":
        from .providers.claude_cli import ClaudeCliProvider

        return ClaudeCliProvider(cfg.model.repo or "claude-haiku-5-5", max_tokens=cfg.sampling.max_tokens)
    if cfg.runtime.provider.startswith("scripted"):
        from .providers.scripted import ScriptedProvider

        return ScriptedProvider(cfg.runtime.provider.partition(":")[2] or "correct")
    if cfg.runtime.provider == "openai-vlm":
        from .providers.openai_vlm import OpenAIVlmProvider

        return OpenAIVlmProvider(base_url or cfg.runtime.base_url, cfg.sampling.temperature, cfg.sampling.max_tokens,
                                 think_budget=cfg.planner.cua_think_budget if cfg.planner.cua_think_budget >= 0 else None)
    if cfg.runtime.provider != "llamacpp":
        raise ValueError(f"unsupported provider {cfg.runtime.provider!r}")
    s = cfg.sampling
    return LlamaCppProvider(base_url or cfg.runtime.base_url, s.temperature, s.top_p, s.top_k, s.seed, s.max_tokens)


def parse_corrections(items: list[str] | None) -> list[tuple[int, str]]:
    """``--correction N:text`` applies a user correction once N tool calls have been made (compact arm)."""
    out = []
    for item in items or []:
        n, _, text = item.partition(":")
        out.append((int(n), text))
    return out


def web_server_args(start_url: str, allow_actions: bool) -> list[str]:
    args = ["--no-desktop"]
    if start_url:
        args += ["--start-url", start_url]
    if allow_actions:
        args.append("--allow-actions")
    return args


@contextlib.asynccontextmanager
async def _session_client(command: list[str], call_timeout: float, client: Any = None):
    """The MCP client of a run: a given one (a voice session keeps one open across requests), else a new one."""
    if client is not None:
        yield client
        return
    async with GrounderClient(command, call_timeout=call_timeout) as fresh:
        yield fresh


async def run_session(args: argparse.Namespace, cfg: RunConfig, client: Any = None) -> dict[str, Any]:
    """One run. ``client``: an open MCP session to reuse (then no server is started or stopped here)."""
    reused = client is not None
    platform, desktop_os = split_platform(args.platform)
    if args.server_command:
        command = shlex.split(args.server_command)
    else:
        extra = web_server_args(args.start_url, args.allow_actions) if platform == "web" else []
        command = server_command(cfg, extra + list(args.server_arg or []))
    limits = Limits(
        max_turns=args.max_turns or cfg.planner.max_turns,
        max_wall_seconds=args.max_wall_seconds or cfg.planner.max_wall_seconds,
        result_chars=cfg.planner.result_chars,
        thinking=cfg.planner.thinking or args.thinking,
        history_window=cfg.planner.history_window, conventions=cfg.planner.conventions,
        stub_chars=cfg.planner.stub_chars, procedures=cfg.planner.procedures,
        postconditions=cfg.planner.postconditions, text_calls=cfg.planner.text_calls,
    )
    provider = build_provider(cfg, args.base_url)
    trace = Trace(args.trace)
    trace.write("config", run_config=cfg.record(), provider=provider.describe(), server_command=command,
                planner_pid=os.getpid())
    started = time.monotonic()
    with RssSampler() as rss:
        async with _session_client(command, args.call_timeout, client) as client:
            ready_ms = round((time.monotonic() - started) * 1000, 1)
            trace.write("mcp_ready", ms=ready_ms, server_info=client.server_info, reused=reused,
                        tools={name: {"description": t.description, "schema": t.schema} for name, t in client.tools.items()},
                        instructions_chars=len(client.instructions))
            arm = args.arm or (cfg.planner.mode if cfg.planner.mode in ("cascade", "skills", "cua", "voice") else cfg.planner.arm)
            if arm == "cua":
                from .cua.session import CuaSession

                session = CuaSession(client, provider, args.goal, platform, limits, trace,
                                     family=cfg.planner.cua_family,
                                     desktop_os=desktop_os or detect_desktop_os(client.instructions, client.tools.values()),
                                     grounded=cfg.planner.cua_grounded, max_side=cfg.planner.cua_max_side,
                                     max_elements=cfg.planner.cua_max_elements, canvas=cfg.planner.cua_canvas)
            elif arm == "voice":
                from .assistant.session import VoiceSession, VoiceSettings

                session = VoiceSession(client, provider, args.goal, platform, limits, trace,
                                       include_instructions=cfg.planner.include_server_instructions,
                                       desktop_os=desktop_os, max_elements=cfg.planner.max_elements,
                                       settings=VoiceSettings(strict=cfg.planner.voice_strict or bool(getattr(args, "no_address_bar", False)),
                                                              learn=cfg.planner.voice_learn,
                                                              planner_fallback=cfg.planner.voice_planner_fallback,
                                                              splitter=cfg.planner.voice_splitter, split_format=cfg.planner.voice_split_format,
                                                              slots=cfg.runtime.slots,
                                                              speculate=cfg.planner.voice_speculate))
            elif arm == "skills":
                from .skills_session import SkillsSession

                session = SkillsSession(client, provider, args.goal, platform, limits, trace,
                                        include_instructions=cfg.planner.include_server_instructions,
                                        desktop_os=desktop_os, max_elements=cfg.planner.max_elements)
            elif arm == "cascade":
                from .cascade import CascadeSession, CascadeSettings, build_scorers

                verifier, router = build_scorers(cfg)
                session = CascadeSession(client, provider, args.goal, platform, limits, trace,
                                         include_instructions=cfg.planner.include_server_instructions, verifier=verifier,
                                         router=router, settings=CascadeSettings(
                                             verifier_threshold=cfg.planner.verifier_threshold,
                                             value_threshold=cfg.planner.value_threshold if cfg.planner.value_threshold >= 0 else None),
                                         desktop_os=desktop_os)
            elif arm == "compact":
                session = CompactSession(client, provider, args.goal, platform, limits, trace,
                                         include_instructions=cfg.planner.include_server_instructions,
                                         max_elements=cfg.planner.max_elements, corrections=parse_corrections(args.correction),
                                         desktop_os=desktop_os, images=cfg.planner.compact_images)
            elif arm == "plain" and args.correction:
                from .corrections import PlainCorrectedSession

                session = PlainCorrectedSession(client, provider, args.goal, platform, limits, trace,
                                                include_instructions=cfg.planner.include_server_instructions,
                                                corrections=parse_corrections(args.correction), desktop_os=desktop_os,
                                                images=cfg.planner.plain_images)
            elif arm == "plain":
                session = PlannerSession(client, provider, args.goal, platform, limits, trace,
                                         include_instructions=cfg.planner.include_server_instructions, desktop_os=desktop_os,
                                         images=cfg.planner.plain_images)
            else:
                raise ValueError(f"unknown planner arm {arm!r}")
            result = await session.run()
            handback = await report_handback(client, result, trace)
    record = {"config_name": cfg.name, "arm": arm, "mcp_ready_ms": ready_ms, **result.record(), **rss.record(),
              "handback_done": handback}
    trace.write("result", **{k: v for k, v in record.items() if k != "steps"})
    return record


def handback_result(outcome: str, message: str) -> dict[str, Any] | None:
    """The ``done`` result for a compact run that ended by asking or stopping: blocked, with the question or reason.
    An ask always reads as a question, so a benchmark can tell a clarifying question from a refusal."""
    text = " ".join((message or "").split())
    if outcome == "asked":
        return {"blocked": text if text.endswith("?") else (text.rstrip(".") + "?" if text else "Which one do you mean?")}
    if outcome == "stopped" and text:
        return {"blocked": text}
    return None


async def report_handback(client: Any, result: Any, trace: Trace) -> bool:
    """A single run (``run``) has no next turn to hand an ask or stop to; when the server offers ``done`` (a
    benchmark proxy does), end the task there so the ending is recorded. Multi-turn sessions never come here."""
    if result.outcome not in ("asked", "stopped") or not result.handback or "done" not in client.tools:
        return False
    payload = handback_result(result.outcome, result.handback)
    if payload is None:
        return False
    receipt = await client.call("done", {"result": payload})
    result.done_args = {"result": payload}
    trace.write("handback_done", outcome=result.outcome, result=payload, error=getattr(receipt, "error", None))
    return True


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    record = asyncio.run(run_session(args, cfg))
    line = json.dumps(record, ensure_ascii=False, default=str)
    if args.result_json:
        Path(args.result_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.result_json).write_text(line + "\n", encoding="utf-8")
    print(line)
    return 0 if record["outcome"] == "done" else 1


def conversation_provider(args: argparse.Namespace, cfg: RunConfig | None) -> Any:
    agent = getattr(args, "agent", "") or ""
    if agent.startswith("scripted:"):
        from .scripted import ScriptedProvider

        return ScriptedProvider(agent.split(":", 1)[1])
    if cfg is None:
        raise ValueError("a model run needs --config")
    return build_provider(cfg, args.base_url)


def conversation_limits(args: argparse.Namespace, cfg: RunConfig | None) -> Limits:
    planner = cfg.planner if cfg else None
    return Limits(
        max_turns=args.max_turns or (planner.max_turns if planner else 25),
        max_wall_seconds=args.max_wall_seconds or (planner.max_wall_seconds if planner else 300.0),
        result_chars=getattr(args, "result_chars", 0) or (planner.result_chars if planner else 12000),
        thinking=bool(planner.thinking) if planner else False,
        history_window=planner.history_window if planner else 0, conventions=planner.conventions if planner else True,
        stub_chars=planner.stub_chars if planner else 120, procedures=planner.procedures if planner else False,
        postconditions=planner.postconditions if planner else True, text_calls=planner.text_calls if planner else False,
    )


def planner_arm(args: argparse.Namespace, cfg: RunConfig | None) -> str:
    """--arm overrides the config's planner.arm; scripted agents and config-less runs use the plain arm."""
    if getattr(args, "agent", ""):
        return "plain"  # the scripted conversation policies emit MCP tool calls
    if getattr(args, "arm", ""):
        return args.arm
    if cfg is None:
        return "plain"
    return "skills" if cfg.planner.mode == "skills" else cfg.planner.arm


async def converse_session(args: argparse.Namespace) -> dict[str, Any]:
    from .conversation import GoalWriter
    from .converse import load_spec, parse_command, run_conversation

    cfg = load_config(args.config) if args.config else None
    spec = load_spec(args.session)
    provider = conversation_provider(args, cfg)
    writer = GoalWriter(provider if args.goal_writer == "model" and not args.agent else None)
    trace = Trace(args.trace)
    trace.write("config", run_config=cfg.record() if cfg else None, agent=args.agent or (cfg.name if cfg else ""),
                provider=provider.describe(), server_command=args.server_command, spec=spec, goal_writer=args.goal_writer)
    started = time.monotonic()
    with RssSampler() as rss:
        async with GrounderClient(shlex.split(args.server_command), call_timeout=args.call_timeout) as client:
            ready_ms = round((time.monotonic() - started) * 1000, 1)
            trace.write("mcp_ready", ms=ready_ms, server_info=client.server_info, tools=sorted(client.tools))
            out = await run_conversation(client, provider, spec, limits=conversation_limits(args, cfg), trace=trace,
                                         goal_writer=writer, turn_check=parse_command(args.turn_check_command),
                                         hook_command=parse_command(args.hook_command),
                                         include_instructions=cfg.planner.include_server_instructions if cfg else True,
                                         arm=planner_arm(args, cfg), max_elements=cfg.planner.max_elements if cfg else 40)
    out.update(mcp_ready_ms=ready_ms, wall_seconds=round(time.monotonic() - started, 2), **rss.record(),
               agent=args.agent or f"planner:{cfg.name if cfg else ''}")
    trace.write("result", **{k: v for k, v in out.items() if k != "turns"})
    return out


def cmd_converse(args: argparse.Namespace) -> int:
    out = asyncio.run(converse_session(args))
    line = json.dumps(out, ensure_ascii=False, default=str)
    if args.result_json:
        Path(args.result_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.result_json).write_text(line + "\n", encoding="utf-8")
    print(line)
    return 0 if out.get("passed") else 1


def cmd_voice(args: argparse.Namespace) -> int:
    from .voice import main_voice

    return main_voice(args)


def parse_time_l(text: str) -> dict[str, int]:
    """Peak figures from macOS /usr/bin/time -l (bytes)."""
    out = {}
    for key, label in (("max_rss_bytes", "maximum resident set size"), ("peak_footprint_bytes", "peak memory footprint")):
        m = re.search(rf"^\s*(\d+)\s+{label}", text, re.M)
        if m:
            out[key] = int(m.group(1))
    return out


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the pinned llama-server under /usr/bin/time -l and sample its RSS until stopped."""
    import psutil

    cfg = load_config(args.config)
    model = cfg.model.resolved_path()
    if not model.is_file():
        print(f"model file not found: {model}", file=sys.stderr)
        return 2
    version = llama_server_version()
    if cfg.runtime.llama_cpp_build and cfg.runtime.llama_cpp_build not in version:
        print(f"llama.cpp build mismatch: config pins {cfg.runtime.llama_cpp_build!r}, found {version!r}", file=sys.stderr)
        return 2
    port = args.port or cfg.runtime.port
    base_url = f"http://127.0.0.1:{port}"
    argv = llama_server_argv(model, port=port, ctx=cfg.runtime.ctx, gpu_layers=cfg.runtime.gpu_layers,
                             extra=list(cfg.runtime.extra_args), slots=cfg.runtime.slots)
    log = Path(args.log or tempfile.mktemp(prefix="llama-server-", suffix=".log"))
    log.parent.mkdir(parents=True, exist_ok=True)
    timefile = log.with_suffix(".time")
    with log.open("w") as fh:
        proc = subprocess.Popen(["/usr/bin/time", "-l", "-o", str(timefile), *argv], stdout=fh, stderr=subprocess.STDOUT)
    stopping = {"flag": False}

    def stop(*_: Any) -> None:
        stopping["flag"] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    peak = 0
    mem_out = Path(args.memory_out) if args.memory_out else None

    def dump(final: bool = False) -> None:
        if not mem_out:
            return
        info = {"config": cfg.name, "llama_cpp": version, "argv": argv, "peak_rss_mb_sampled": round(peak / 2**20, 1),
                "final": final, "time": round(time.time(), 1)}
        if final and timefile.exists():
            parsed = parse_time_l(timefile.read_text())
            info.update({k.replace("_bytes", "_mb"): round(v / 2**20, 1) for k, v in parsed.items()})
        mem_out.parent.mkdir(parents=True, exist_ok=True)
        mem_out.write_text(json.dumps(info, indent=1) + "\n")

    try:
        wait_healthy(base_url, timeout=300)
        print(f"llama-server ready at {base_url} ({version})", flush=True)
        last_dump = 0.0
        while not stopping["flag"] and proc.poll() is None:
            try:
                kids = psutil.Process(proc.pid).children(recursive=True)
                peak = max(peak, sum(k.memory_info().rss for k in kids))
            except psutil.Error:
                pass
            if time.monotonic() - last_dump > 5:
                dump()
                last_dump = time.monotonic()
            time.sleep(0.25)
    finally:
        for child in psutil.Process(proc.pid).children(recursive=True) if proc.poll() is None else []:
            child.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        dump(final=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="grounder-planner", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run one goal headlessly")
    run.add_argument("--goal", required=True)
    run.add_argument("--platform", choices=("web", "desktop", "windows", "macos"), default="web",
                     help="desktop detects the OS from the server; windows/macos name it")
    run.add_argument("--config", required=True)
    run.add_argument("--trace", default="", help="JSONL trace path")
    run.add_argument("--result-json", default="")
    run.add_argument("--start-url", default="")
    run.add_argument("--allow-actions", action="store_true")
    run.add_argument("--server-command", default="", help="override the full MCP server command (shell-quoted)")
    run.add_argument("--server-arg", action="append", help="extra argument for tiny-grounder (repeatable)")
    run.add_argument("--base-url", default="", help="override runtime.base_url")
    run.add_argument("--max-turns", type=int, default=0)
    run.add_argument("--max-wall-seconds", type=float, default=0.0)
    run.add_argument("--call-timeout", type=float, default=120.0)
    run.add_argument("--thinking", action="store_true", help="enable model thinking (off by default)")
    run.add_argument("--arm", choices=("plain", "compact", "cascade", "skills", "cua", "voice"), default="", help="override planner.arm / planner.mode")
    run.add_argument("--correction", action="append", help="N:text, a user correction after N calls (compact arm)")
    run.set_defaults(func=cmd_run)
    conv = sub.add_parser("converse", help="run a multi-turn session spec (utterances and timing hooks)")
    conv.add_argument("--session", required=True, help="session spec JSON")
    conv.add_argument("--config", default="", help="planner config TOML (model runs)")
    conv.add_argument("--agent", default="", help="scripted:<policy> instead of a model")
    conv.add_argument("--arm", choices=("plain", "compact", "skills"), default="", help="override planner.arm")
    conv.add_argument("--server-command", required=True, help="the MCP server command (shell-quoted)")
    conv.add_argument("--turn-check-command", default="", help="harness checker run after each turn (shell-quoted)")
    conv.add_argument("--hook-command", default="", help="harness command for activate_app hooks (shell-quoted)")
    conv.add_argument("--goal-writer", choices=("model", "template"), default="model")
    conv.add_argument("--trace", default="")
    conv.add_argument("--result-json", default="")
    conv.add_argument("--base-url", default="")
    conv.add_argument("--max-turns", type=int, default=0)
    conv.add_argument("--result-chars", type=int, default=0, help="receipt characters shown per call (default: config)")
    conv.add_argument("--max-wall-seconds", type=float, default=0.0)
    conv.add_argument("--call-timeout", type=float, default=120.0)
    conv.set_defaults(func=cmd_converse)
    voice = sub.add_parser("voice", help="feed recorded utterances through speech, the conversation and spoken replies")
    voice.add_argument("--audio", nargs="+", required=True, help="WAV files, or a folder with manifest.jsonl")
    voice.add_argument("--backend", choices=("apple", "parakeet"), default="apple")
    voice.add_argument("--apple-vm", action="store_true", help="run the Apple helper in the test VM over ssh")
    voice.add_argument("--session", default="", help="optional session spec: turn checks and hooks by index")
    voice.add_argument("--config", default="")
    voice.add_argument("--agent", default="")
    voice.add_argument("--arm", choices=("plain", "compact"), default="", help="override planner.arm")
    voice.add_argument("--server-command", required=True)
    voice.add_argument("--turn-check-command", default="")
    voice.add_argument("--hook-command", default="")
    voice.add_argument("--goal-writer", choices=("model", "template"), default="model")
    voice.add_argument("--location", default="")
    voice.add_argument("--speak", choices=("say", "file", "none"), default="file",
                       help="spoken replies: speakers, an audio file per reply (default; no host audio), or off")
    voice.add_argument("--out", default="", help="folder for the result, trace and reply audio")
    voice.add_argument("--base-url", default="")
    voice.add_argument("--max-turns", type=int, default=0)
    voice.add_argument("--result-chars", type=int, default=0, help="receipt characters shown per call (default: config)")
    voice.add_argument("--max-wall-seconds", type=float, default=0.0)
    voice.add_argument("--call-timeout", type=float, default=120.0)
    voice.set_defaults(func=cmd_voice)
    serve = sub.add_parser("serve", help="start the pinned llama-server and record its peak memory")
    serve.add_argument("--config", required=True)
    serve.add_argument("--log", default="")
    serve.add_argument("--memory-out", default="")
    serve.add_argument("--port", type=int, default=0, help="override runtime.port (another session may hold it)")
    serve.set_defaults(func=cmd_serve)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
