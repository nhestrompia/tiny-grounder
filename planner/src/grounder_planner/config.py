"""Pinned run configuration, loaded from TOML and written verbatim into every trace."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ModelConfig:
    repo: str = ""
    revision: str = ""
    file: str = ""
    quant: str = ""
    path: str = ""  # explicit GGUF path; else resolved from the Hugging Face cache
    sha256: str = ""  # expected SHA-256 of the GGUF (the Hub's LFS hash); checked by verify_file

    def resolved_path(self) -> Path:
        if self.path:
            return Path(os.path.expanduser(self.path))
        hub = Path(os.environ.get("HF_HUB_CACHE") or Path(os.environ.get("HF_HOME", "~/.cache/huggingface")).expanduser() / "hub")
        return hub.expanduser() / f"models--{self.repo.replace('/', '--')}" / "snapshots" / self.revision / self.file

    def verify_file(self, chunk: int = 1 << 24) -> dict[str, Any]:
        """Hash the resolved GGUF and compare it with the pinned ``sha256`` (no pin: ``match`` is None)."""
        import hashlib

        path = self.resolved_path()
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            while block := fh.read(chunk):
                digest.update(block)
        actual = digest.hexdigest()
        return {"path": str(path), "bytes": path.stat().st_size, "sha256": actual,
                "match": (actual == self.sha256.lower()) if self.sha256 else None}


@dataclass(frozen=True)
class RuntimeConfig:
    provider: str = "llamacpp"
    llama_cpp_build: str = ""
    base_url: str = "http://127.0.0.1:8091"
    port: int = 8091
    ctx: int = 32768
    gpu_layers: int = 99
    chat_template: str = "embedded"  # the GGUF's own Jinja template, rendered by llama-server --jinja
    extra_args: tuple[str, ...] = ()
    slots: int = 1  # llama-server -np: each slot keeps its own prompt cache (voice: split, re-plan, picks/answers)


@dataclass(frozen=True)
class SamplingConfig:
    temperature: float = 0.0
    top_p: float = 1.0
    top_k: int = 0
    seed: int = 0
    max_tokens: int = 1024


@dataclass(frozen=True)
class PlannerConfig:
    thinking: bool = False
    max_turns: int = 25
    max_wall_seconds: float = 300.0
    result_chars: int = 12000
    include_server_instructions: bool = True
    arm: str = "plain"  # plain: model picks MCP tool calls; compact: validated JSON decisions over a compact state
    max_elements: int = 40  # compact arm: salient elements shown per step
    # plain arm: send screenshots as images to a provider that accepts them. Off by default: the plain arm's recorded
    # training data reads screenshots as OCR text, and the local models are text-only.
    plain_images: bool = False
    # compact arm: show screenshots to a provider that accepts images (false = text-only, as the local models are)
    compact_images: bool = True
    conventions: bool = True  # plain arm prompt v2: tiny-grounder's platform conventions verbatim (False = prompt v1)
    history_window: int = 0  # plain arm: latest receipts kept in full; older ones cut to stub_chars (0 = all)
    stub_chars: int = 120
    procedures: bool = False  # plain arm: app procedure cards in the prompt plus the planner-run macro tools
    postconditions: bool = True  # with procedures: macro postcondition checks and the done gate
    text_calls: bool = False  # plain arm: dispatch the first tool call the model wrote as text
    # mode "skills": the model picks one generic skill per turn and the planner runs it (skills_session.py).
    # mode "cascade": rules, a goal-met verifier, a next-tool router and model-filled arguments (cascade.py).
    # verifier/router: an exported ONNX model directory, "llama:<base_url>" (label log-probabilities on a
    # llama-server; empty base_url = runtime.base_url), or "" (no verifier; the model picks the tool).
    mode: str = ""
    verifier: str = ""
    router: str = ""
    verifier_threshold: float = 0.9  # action goals
    value_threshold: float = -1.0  # goals that ask for a value; < 0 = verifier_threshold
    # mode "cua": a computer-use VLM acts from screenshots in its native format (cua/session.py).
    voice_strict: bool = False  # voice mode: no address-bar URLs (the browser's default search and the site's own UI)
    voice_learn: bool = False  # voice mode: learned recipes (never in benchmark configs)
    voice_planner_fallback: bool = True  # voice mode: the skills planner takes over an unfinished request
    voice_splitter: str = "json"  # voice mode: "json" (E2B json_schema split) or "grammar" (slot-form GBNF splitter)
    voice_split_format: str = "json"  # the grammar splitter's output: "json" ({"steps": [...]}) or "kv" (one type|key=value line per step, v6)
    voice_speculate: bool = False  # voice mode (v6): a rules-first open of a named app or address runs while the split decodes
    cua_family: str = ""  # mage | fara | scalecua | holo (prompt and action format)
    cua_grounded: bool = False  # also show tiny-grounder's element list and accept refs
    cua_max_side: int = 1280  # screenshot max_side requested from tiny-grounder
    cua_max_elements: int = 60
    cua_think_budget: int = -1  # >= 0 caps the model's <think> block (Mage); -1 leaves it alone
    cua_canvas: str = ""  # "WxH" overrides the family's harness canvas (smaller = faster prefill)  # grounded list / web point resolution candidates


@dataclass(frozen=True)
class SpeechConfig:
    """grounder-voice speech input. ``asr``: "tinyasr" (the default: TinyASR en-ru-uk through the resident helper, the
    on-screen names as context phrases; docs/voice-v0.md, "TinyASR in the agent") or "parakeet" (Parakeet TDT 0.6B v2
    int8, no biasing)."""

    asr: str = "tinyasr"
    tinyasr_pack: str = "en-ru-uk"
    context_score: float = 1.3  # on-screen names (the study's best one-pack setting)
    interrupts: bool = True  # tinyasr: the always-on interrupt listener, a second session on the same model
    interrupt_score: float = 1.5
    pad_ms: int = 300  # silence appended before a turn is finished
    beam: int = 4
    threads: int = 4


@dataclass(frozen=True)
class ServerConfig:
    command: tuple[str, ...] = ()  # empty: the installed tiny-grounder executable
    profile: str = "small"


@dataclass(frozen=True)
class RunConfig:
    name: str = ""
    model: ModelConfig = field(default_factory=ModelConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    sampling: SamplingConfig = field(default_factory=SamplingConfig)
    planner: PlannerConfig = field(default_factory=PlannerConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    speech: SpeechConfig = field(default_factory=SpeechConfig)
    hardware: str = ""
    tool_commit: str = ""
    source: str = ""

    def record(self) -> dict[str, Any]:
        out = asdict(self)
        out["model"]["resolved_path"] = str(self.model.resolved_path())
        return out


def _section(cls: type, data: dict[str, Any]) -> Any:
    known = {f for f in cls.__dataclass_fields__}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"unknown {cls.__name__} keys: {', '.join(sorted(unknown))}")
    values = {k: tuple(v) if isinstance(v, list) else v for k, v in data.items()}
    return cls(**values)


def load_config(path: str | Path | None, overrides: dict[str, Any] | None = None) -> RunConfig:
    data: dict[str, Any] = {}
    if path:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    for dotted, value in (overrides or {}).items():
        node = data
        *parents, leaf = dotted.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    cfg = RunConfig(
        name=str(data.get("name", "")),
        model=_section(ModelConfig, data.get("model", {})),
        runtime=_section(RuntimeConfig, data.get("runtime", {})),
        sampling=_section(SamplingConfig, data.get("sampling", {})),
        planner=_section(PlannerConfig, data.get("planner", {})),
        server=_section(ServerConfig, data.get("server", {})),
        speech=_section(SpeechConfig, data.get("speech", {})),
        hardware=str(data.get("hardware", "")),
        tool_commit=str(data.get("tool_commit", "")),
        source=str(path or ""),
    )
    if cfg.tool_commit in ("", "auto"):
        cfg = RunConfig(**{**cfg.__dict__, "tool_commit": git_commit(Path(path).resolve().parent if path else None)})
    if cfg.hardware in ("", "auto"):
        cfg = RunConfig(**{**cfg.__dict__, "hardware": hardware_string()})
    return cfg


def git_commit(cwd: str | Path | None = None) -> str:
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, cwd=cwd)
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, timeout=10, cwd=cwd)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    sha = proc.stdout.strip() or "unknown"
    return sha + ("-dirty" if dirty.stdout.strip() else "")


def hardware_string() -> str:
    def sysctl(key: str) -> str:
        try:
            return subprocess.run(["sysctl", "-n", key], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    chip = sysctl("machdep.cpu.brand_string")
    mem = sysctl("hw.memsize")
    try:
        osv = subprocess.run(["sw_vers", "-productVersion"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        osv = ""
    gb = f"{int(mem) // 2**30} GB" if mem.isdigit() else ""
    return ", ".join(part for part in (chip, gb, f"macOS {osv}" if osv else "") if part) or "unknown"


def server_command(cfg: RunConfig, extra: list[str] | None = None) -> list[str]:
    """The tiny-grounder launch command: configured, else the installed executable with the configured profile."""
    if cfg.server.command:
        cmd = list(cfg.server.command)
    else:
        exe = os.environ.get("TINY_GROUNDER") or shutil.which("tiny-grounder")
        if not exe:
            raise FileNotFoundError("tiny-grounder executable not found; install it or set TINY_GROUNDER")
        cmd = [*shlex.split(exe), "--profile", cfg.server.profile]
    return cmd + list(extra or [])
