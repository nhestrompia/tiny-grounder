"""Command set and audio manifests.

``commands.jsonl``: one command per line::

    {"id": "c01", "text": "Find my latest hosting invoice", "critical": ["latest", "hosting invoice"],
     "category": "file", "stop": false, "say": "optional spoken form for TTS"}

``manifest.jsonl`` (next to the audio): one clip per line::

    {"clip": "c01-samantha-r180.wav", "id": "c01", "voice": "Samantha", "rate": 180, "noise_snr_db": null,
     "source": "say"}

``clip`` is relative to the manifest's folder. Real recordings use the same manifest with
``"source": "recording"`` and may omit voice and rate; ``text``/``critical`` may be given per clip,
otherwise they come from the command with the same ``id``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Command:
    id: str
    text: str
    critical: tuple[str, ...]
    category: str = ""
    stop: bool = False
    say: str = ""

    @property
    def spoken(self) -> str:
        return self.say or self.text


@dataclass(frozen=True)
class Clip:
    path: Path
    command: Command
    voice: str = ""
    rate: int | None = None
    noise_snr_db: float | None = None
    source: str = "say"
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def key(self) -> str:
        return self.path.name


class ManifestError(ValueError):
    pass


def _jsonl(path: Path) -> list[dict]:
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ManifestError(f"{path}:{n}: invalid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ManifestError(f"{path}:{n}: expected an object")
        rows.append(row)
    return rows


def _command(row: dict, where: str) -> Command:
    missing = [k for k in ("id", "text") if not row.get(k)]
    if missing:
        raise ManifestError(f"{where}: missing {', '.join(missing)}")
    crit = row.get("critical", [])
    if not isinstance(crit, list) or not all(isinstance(c, str) and c.strip() for c in crit):
        raise ManifestError(f"{where}: critical must be a list of non-empty strings")
    return Command(id=str(row["id"]), text=str(row["text"]), critical=tuple(crit), category=str(row.get("category", "")),
                   stop=bool(row.get("stop", False)), say=str(row.get("say", "")))


def load_commands(path: Path) -> dict[str, Command]:
    out: dict[str, Command] = {}
    for i, row in enumerate(_jsonl(path), 1):
        cmd = _command(row, f"{path}: row {i}")
        if cmd.id in out:
            raise ManifestError(f"{path}: duplicate id {cmd.id!r}")
        out[cmd.id] = cmd
    return out


def load_manifest(manifest: Path, commands: dict[str, Command] | None = None, *, check_files: bool = True) -> list[Clip]:
    """Parse a clip manifest. ``commands`` supplies text and critical words for clips that omit them."""
    commands = commands or {}
    base = manifest.parent
    clips: list[Clip] = []
    seen: set[str] = set()
    for i, row in enumerate(_jsonl(manifest), 1):
        where = f"{manifest}: row {i}"
        if not row.get("clip"):
            raise ManifestError(f"{where}: missing clip")
        cid = str(row.get("id", ""))
        if "text" in row:
            prior = commands.get(cid)
            merged = {"id": cid or str(row["clip"]), "critical": list(prior.critical) if prior else [],
                      "category": prior.category if prior else "", "stop": prior.stop if prior else False}
            merged.update({k: row[k] for k in ("text", "critical", "category", "stop", "say") if k in row})
            cmd = _command(merged, where)
        elif cid in commands:
            cmd = commands[cid]
        else:
            raise ManifestError(f"{where}: unknown command id {cid!r} and no text given")
        path = (base / row["clip"]).resolve()
        if check_files and not path.is_file():
            raise ManifestError(f"{where}: audio file not found: {path}")
        if path.name in seen:
            raise ManifestError(f"{where}: duplicate clip {path.name}")
        seen.add(path.name)
        rate = row.get("rate")
        snr = row.get("noise_snr_db")
        known = {"clip", "id", "text", "critical", "category", "stop", "say", "voice", "rate", "noise_snr_db", "source"}
        clips.append(Clip(path=path, command=cmd, voice=str(row.get("voice", "")), rate=int(rate) if rate is not None else None,
                          noise_snr_db=float(snr) if snr is not None else None, source=str(row.get("source", "recording")),
                          extra={k: v for k, v in row.items() if k not in known}))
    return clips
