"""The engine config: which model, where the LLM runs and the llama-server arguments, from files rather than code.

Two TOML files, the second overriding the first:

* ``configs/engine/models.toml`` (shipped, in the bundle's configs dir): the model catalog and the RAM rule;
* the per-user ``engine.toml`` in the state dir (or ``serve --engine-config PATH``, or $GROUNDER_VOICE_ENGINE_CONFIG),
  optional. It may add or change ``[models.<key>]`` entries (field by field), pick a model, name a planner config,
  point at a remote llama-server, and change the llama-server arguments in ``[llama]``.

Command-line flags (``--model``, ``--config``, ``--llm-url``, ``--reuse-llama``, ``--llama-server``) override both.
The format is in docs/voice-engine-protocol.md ("Engine config").
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import paths

CATALOG = "engine/models.toml"
TOP_KEYS = {"default", "low_ram_model", "low_ram_gb", "model", "config", "llm_url", "reuse_llama", "models", "llama"}
MODEL_KEYS = {"label", "url", "file", "sha256", "size", "gz_sha256", "config", "dev", "path", "overrides"}
LLAMA_KEYS = {"binary", "ctx", "gpu_layers", "slots", "extra_args", "add_args", "reuse_running", "never_reuse_ports"}


class EngineConfigError(ValueError):
    pass


@dataclass
class LlamaArgs:
    binary: str = ""
    ctx: int | None = None
    gpu_layers: int | None = None
    slots: int | None = None
    extra_args: list[str] | None = None  # replaces the planner config's runtime.extra_args
    add_args: list[str] = field(default_factory=list)  # appended after them (e.g. KV-cache types)
    reuse_running: bool = True  # reuse a llama-server already running this model on this machine
    # ports of servers that are never reused though they run the model (a benchmark's candidate server)
    never_reuse_ports: list[int] = field(default_factory=list)

    def overrides(self, base_extra: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
        """Planner-config overrides (``runtime.*``) for these arguments."""
        out: dict[str, Any] = {}
        for key in ("ctx", "gpu_layers", "slots"):
            value = getattr(self, key)
            if value is not None:
                out[f"runtime.{key}"] = value
        if self.extra_args is not None or self.add_args:
            extra = list(self.extra_args if self.extra_args is not None else base_extra) + list(self.add_args)
            out["runtime.extra_args"] = extra
        return out


@dataclass
class EngineConfig:
    models: dict[str, dict[str, Any]]
    default: str = "e4b"
    low_ram_model: str = ""
    low_ram_gb: float = 16.0
    model: str = ""  # "" or "auto": the RAM rule; else a key of ``models``
    config: str = ""  # a planner config in place of the model's
    llm_url: str = ""  # a llama-server elsewhere (e.g. another computer): no local server, no GGUF download
    reuse_llama: str = ""
    llama: LlamaArgs = field(default_factory=LlamaArgs)
    sources: list[str] = field(default_factory=list)

    def entry(self, key: str) -> dict[str, Any]:
        if key not in self.models:
            raise EngineConfigError(f"unknown model {key!r} (known: {', '.join(sorted(self.models))})")
        return self.models[key]


def user_config_path() -> Path:
    env = os.environ.get("GROUNDER_VOICE_ENGINE_CONFIG", "").strip()
    return Path(env).expanduser() if env else paths.state_dir() / "engine.toml"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise EngineConfigError(f"{path}: {exc}") from exc
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise EngineConfigError(f"{path}: unknown keys: {', '.join(sorted(unknown))}")
    for key, entry in (data.get("models") or {}).items():
        if not isinstance(entry, dict):
            raise EngineConfigError(f"{path}: [models.{key}] must be a table")
        bad = set(entry) - MODEL_KEYS
        if bad:
            raise EngineConfigError(f"{path}: [models.{key}] unknown keys: {', '.join(sorted(bad))}")
    bad = set(data.get("llama") or {}) - LLAMA_KEYS
    if bad:
        raise EngineConfigError(f"{path}: [llama] unknown keys: {', '.join(sorted(bad))}")
    return data


def _resolve(value: str, base: Path, shipped_ok: bool = False) -> str:
    """A relative path in the user file is relative to that file (~ expanded). A planner config that is not there
    (``shipped_ok``) stays a bare name: one of the shipped configs."""
    if not value:
        return value
    p = Path(os.path.expanduser(value))
    if p.is_absolute():
        return str(p)
    here = base / p
    return str(here) if here.exists() or not shipped_ok else value


def load_engine_config(user: str | Path | None = None, catalog: Path | None = None) -> EngineConfig:
    catalog = catalog or paths.configs_dir() / CATALOG
    merged = _read(catalog)
    models = {k: dict(v) for k, v in (merged.get("models") or {}).items()}
    sources = [str(catalog)]
    explicit = user is not None and str(user) != ""
    upath = Path(user).expanduser() if explicit else user_config_path()
    if upath.is_file():
        data = _read(upath)
        sources.append(str(upath))
        base = upath.resolve().parent
        for key, entry in (data.get("models") or {}).items():
            entry = dict(entry)
            for k in ("config", "path"):
                if entry.get(k):
                    entry[k] = _resolve(str(entry[k]), base, shipped_ok=k == "config")
            models.setdefault(key, {}).update(entry)
        if data.get("config"):
            data["config"] = _resolve(str(data["config"]), base, shipped_ok=True)
        merged = {**merged, **{k: v for k, v in data.items() if k not in ("models", "llama")},
                  "llama": {**(merged.get("llama") or {}), **(data.get("llama") or {})}}
    elif explicit:
        raise EngineConfigError(f"engine config not found: {upath}")
    llama = merged.get("llama") or {}
    cfg = EngineConfig(
        models=models, default=str(merged.get("default", "e4b")), low_ram_model=str(merged.get("low_ram_model", "")),
        low_ram_gb=float(merged.get("low_ram_gb", 16)), model=str(merged.get("model", "")),
        config=str(merged.get("config", "")), llm_url=str(merged.get("llm_url", "")).rstrip("/"),
        reuse_llama=str(merged.get("reuse_llama", "")).rstrip("/"),
        llama=LlamaArgs(binary=str(llama.get("binary", "")), ctx=llama.get("ctx"), gpu_layers=llama.get("gpu_layers"),
                        slots=llama.get("slots"),
                        extra_args=[str(a) for a in llama["extra_args"]] if "extra_args" in llama else None,
                        add_args=[str(a) for a in llama.get("add_args", [])],
                        reuse_running=bool(llama.get("reuse_running", True)),
                        never_reuse_ports=[int(p) for p in llama.get("never_reuse_ports", [])]),
        sources=sources)
    for key in filter(None, (cfg.default, cfg.low_ram_model, cfg.model if cfg.model != "auto" else "")):
        cfg.entry(key)
    for key, entry in cfg.models.items():
        if not entry.get("file") and not entry.get("path"):
            raise EngineConfigError(f"[models.{key}] needs file (with url and sha256) or path")
        if entry.get("url") and not entry.get("sha256"):
            raise EngineConfigError(f"[models.{key}] downloads must be pinned: url without sha256")
    return cfg
