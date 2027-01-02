#!/usr/bin/env python3
"""Local-only diagnostic review of Grounder Voice trial session logs.

Reads ``<data>/logs/sessions/session-*.jsonl`` (the latest session by default, or a file/directory given on the
command line) and prints recorded counts: ignored/dropped speech by safe reason category, action outcomes,
corrections while acting, failed steps, timeouts, engine errors and outcome latency.

Local only: no network, no audio, no action replay, no files written, no intent inference. The default report prints
only allowlisted enum/category labels, never freeform log fields. Raw details and recorded words are hidden unless
``--show-transcripts`` is passed, and are then sanitized and printed to this terminal only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

APP = "GrounderVoice"

# Default output is restricted to these fixed vocabularies. Anything else becomes "other" (or "unknown" if absent).
SAFE_IGNORE_REASONS = frozenset({
    "too short", "no words", "stop with nothing running", "classifier error", "ambiguous choice",
    "background", "filler", "not a request",
})
SAFE_DROP_REASONS = frozenset({"busy", "not listening"})
SAFE_INTERRUPT_KINDS = frozenset({
    "correction", "addition", "stop", "hold", "resume", "other", "request", "answer",
})
SAFE_STATUSES = frozenset({
    "done-verified", "done-unverified", "done", "done-unknown", "blocked", "error", "stopped", "asked", "failed",
})
SAFE_STEP_TYPES = frozenset({
    "open", "open_item", "open_folder", "read", "click", "type", "select", "set_value", "toggle", "scroll",
    "key", "press_key", "drag", "move", "wait", "ask", "quit", "launch", "switch", "find", "copy", "paste",
    "delete", "create", "rename", "save", "focus", "search", "navigate", "go_back", "go_forward", "refresh",
    "play", "pause", "volume", "mute", "screenshot", "stop",
})
SAFE_ERROR_CODES = frozenset({
    "listener", "request_failed", "startup_failed", "health", "llm_down", "busy", "not_ready", "bad_command",
})
_BIDI_CONTROLS = frozenset({0x2028, 0x2029, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069})


def _home() -> Path:
    return Path.home()


def state_dir() -> Path:
    env = os.environ.get("GROUNDER_VOICE_STATE_DIR")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return _home() / "Library" / "Application Support" / APP
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or _home() / "AppData" / "Roaming") / APP
    return Path(os.environ.get("XDG_DATA_HOME") or _home() / ".local" / "share") / APP


def data_dir() -> Path:
    env = os.environ.get("GROUNDER_VOICE_DATA_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or _home() / "AppData" / "Local") / APP
    return state_dir()


def sessions_dir() -> Path:
    return data_dir() / "logs" / "sessions"


def _session_part(path: Path) -> tuple[str, int]:
    """Base session name and rotation part (0 for the current file, 1..N for older rotated parts)."""
    stem = path.name[:-len(".jsonl")] if path.name.endswith(".jsonl") else path.name
    base, dot, tail = stem.rpartition(".")
    if dot and tail.isdigit():
        return base, int(tail)
    return stem, 0


def session_groups(directory: Path) -> dict[str, list[Path]]:
    """Session files in ``directory`` grouped by session name, each in chronological rotation order."""
    grouped: dict[str, list[tuple[int, Path]]] = defaultdict(list)
    if not directory.is_dir():
        return {}
    for path in directory.glob("session-*.jsonl"):
        if path.is_file():
            base, part = _session_part(path)
            grouped[base].append((part, path))
    out: dict[str, list[Path]] = {}
    for base, items in grouped.items():
        # rotation renames current -> .1 -> .2, so chronological order is highest part ... .1, then the current file
        items.sort(key=lambda item: (0, -item[0]) if item[0] > 0 else (1, 0))
        out[base] = [path for _, path in items]
    return out


def _latest_session_in(directory: Path) -> list[Path]:
    groups = session_groups(directory)
    if not groups:
        raise FileNotFoundError(f"no session-*.jsonl logs found in {directory}")

    def freshness(item: tuple[str, list[Path]]) -> tuple[float, str]:
        base, files = item
        newest = 0.0
        for path in files:
            try:
                newest = max(newest, path.stat().st_mtime)
            except OSError:
                pass
        return newest, base

    return max(groups.items(), key=freshness)[1]


def resolve_session(target: str | None = None) -> list[Path]:
    """The files to read: an explicit file, the latest session in an explicit directory, or the latest default."""
    if target is None or target == "":
        return _latest_session_in(sessions_dir())
    path = Path(target).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"session log path does not exist: {path}")
    if path.is_dir():
        return _latest_session_in(path)
    return [path]


def _clean(value: Any, limit: int = 300) -> str:
    """Single-line printable text for opt-in output: strip terminal control, bidi and line-break characters."""
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    chars: list[str] = []
    for ch in value:
        code = ord(ch)
        if code in _BIDI_CONTROLS or code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            chars.append(" ")
        else:
            chars.append(ch)
    return " ".join("".join(chars).split())[:limit]


def _txt(value: Any) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _num(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if math.isfinite(number):
            return number
    return None


def _rid(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _enum(value: Any, allowed: frozenset[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    key = value.strip().lower()
    return key if key in allowed else "other"


def _status_enum(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    key = value.strip().lower()
    if key in SAFE_STATUSES:
        return key
    # Any other "done..." value is a completion without a known verification level; never count it as verified.
    return "done-unknown" if key.startswith("done") else "other"


def _interrupt_kind(record: dict[str, Any]) -> str:
    """The turn kind of an 'interrupt' listen record, restricted to safe categories."""
    for key in ("turn_kind", "intent", "listen_kind", "subkind"):
        if _txt(record.get(key)):
            return _enum(record.get(key), SAFE_INTERRUPT_KINDS)
    verdict = record.get("verdict")
    if isinstance(verdict, dict) and _txt(verdict.get("kind")):
        return _enum(verdict.get("kind"), SAFE_INTERRUPT_KINDS)
    return "unknown"


@dataclass
class RequestRow:
    status: str | None = None
    ms: float | None = None
    asked: bool = False


@dataclass
class Review:
    files: list[Path]
    lines: int = 0
    blank: int = 0
    records: int = 0
    malformed: int = 0
    other_records: int = 0
    listen_events: Counter[str] = field(default_factory=Counter)
    ignored: Counter[str] = field(default_factory=Counter)
    dropped: Counter[str] = field(default_factory=Counter)
    interrupts: Counter[str] = field(default_factory=Counter)
    followup_corrections: int = 0
    requests: dict[str, RequestRow] = field(default_factory=dict)
    failed_steps: Counter[str] = field(default_factory=Counter)
    timeouts: int = 0
    engine_errors: Counter[str] = field(default_factory=Counter)
    details: list[tuple[str, str]] = field(default_factory=list)
    transcripts: list[tuple[str, str]] = field(default_factory=list)


def analyze(paths: Iterable[Path], *, keep_transcripts: bool = False) -> Review:
    """Read session JSONL file(s). Malformed or partial lines are counted and skipped; nothing is written."""
    review = Review(files=[Path(path) for path in paths])
    missing_n = 0

    def transcript(label: str, *fields: Any) -> None:
        if not keep_transcripts:
            return
        for value in fields:
            text = _txt(value)
            if text:
                review.transcripts.append((label, text))
                return

    def detail(label: str, value: Any) -> None:
        if keep_transcripts and _txt(value):
            review.details.append((label, _txt(value)))

    def req_row(key: str | None) -> RequestRow:
        nonlocal missing_n
        if key is None:
            missing_n += 1
            key = f"?missing-{missing_n}"
        return review.requests.setdefault(key, RequestRow())

    for path in review.files:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                review.lines += 1
                line = raw.strip()
                if not line:
                    review.blank += 1
                    continue
                try:
                    record = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    review.malformed += 1
                    continue
                if not isinstance(record, dict):
                    review.malformed += 1
                    continue
                review.records += 1
                kind = record.get("kind")

                if kind == "listen":
                    ev = _enum(record.get("ev"), frozenset({
                        "speech_started", "partial", "turn_committed", "ignored", "request", "answer",
                        "dropped", "interrupt"}))
                    review.listen_events[ev] += 1
                    if ev == "ignored":
                        reason = _enum(record.get("reason"), SAFE_IGNORE_REASONS)
                        review.ignored[reason] += 1
                        detail(f"ignored detail [{reason}]", record.get("detail"))
                        transcript(f"ignored speech [{reason}] heard", record.get("heard"), record.get("text"))
                    elif ev == "dropped":
                        reason = _enum(record.get("reason"), SAFE_DROP_REASONS)
                        review.dropped[reason] += 1
                        transcript(f"dropped speech [{reason}]", record.get("text"), record.get("heard"))
                    elif ev == "interrupt":
                        ikind = _interrupt_kind(record)
                        review.interrupts[ikind] += 1
                        transcript(f"while acting [{ikind}] heard", record.get("heard"), record.get("text"))
                    elif ev == "request":
                        verdict = record.get("verdict")
                        if isinstance(verdict, dict) and "correction" in _txt(verdict.get("reason")).lower():
                            review.followup_corrections += 1
                        transcript("request heard", record.get("heard"), record.get("text"))
                    elif ev == "answer":
                        transcript("answer heard", record.get("heard"), record.get("text"))

                elif kind == "request":
                    req_row(_rid(record.get("rid")))
                    transcript("request", record.get("text"), record.get("heard"))

                elif kind == "outcome":
                    row = req_row(_rid(record.get("rid")))
                    status = _status_enum(record.get("status"))
                    if status:
                        row.status = status
                    ms = _num(record.get("ms"))
                    if ms is not None:
                        row.ms = ms
                    steps = record.get("steps")
                    if isinstance(steps, list):
                        for step in steps:
                            if isinstance(step, dict) and step.get("ok") is False:
                                stype = _enum(step.get("type"), SAFE_STEP_TYPES)
                                review.failed_steps[stype] += 1
                                detail(f"failed step [{stype}]",
                                       f"{_txt(step.get('type')) or 'unknown'}: "
                                       f"{_txt(step.get('error')) or 'failed'}")
                    status_label = status or "unknown"
                    transcript(f"outcome [{status_label}] summary", record.get("summary"),
                               record.get("evidence"))

                elif kind == "timeout":
                    review.timeouts += 1
                    detail("timeout step", record.get("step") or "unknown")

                elif kind == "event":
                    etype = record.get("type")
                    if etype == "ask":
                        ask_rid = _rid(record.get("rid"))
                        if ask_rid is not None:
                            review.requests.setdefault(ask_rid, RequestRow()).asked = True
                        transcript("question", record.get("question"))
                    elif etype == "done":
                        row = req_row(_rid(record.get("rid")))
                        if row.status is None:
                            row.status = _status_enum(record.get("outcome")) or "done"
                            if row.ms is None:
                                row.ms = _num(record.get("ms"))
                    elif etype == "error":
                        review.engine_errors[_enum(record.get("code"), SAFE_ERROR_CODES)] += 1
                    else:
                        review.other_records += 1

                else:
                    review.other_records += 1
    return review


def _status_of(row: RequestRow) -> str | None:
    if row.status is not None:
        return row.status
    return "asked" if row.asked else None


def classify_status(status: str | None) -> str:
    if status is None:
        return "no outcome recorded"
    if status == "done-verified":
        return "completed verified"
    if status == "done-unverified":
        return "completed unverified"
    if status in ("done", "done-unknown"):
        return "completed verification unknown"
    if status in ("blocked", "error", "failed"):
        return "failed"
    if status == "stopped":
        return "stopped"
    if status == "asked":
        return "asked"
    return "other"


def _ordered(counter: Counter[str]) -> list[tuple[str, int]]:
    return sorted(counter.items(), key=lambda item: (-item[1], item[0]))


def _ms(value: float) -> str:
    return f"{round(value):d}"


def render(review: Review, *, show_transcripts: bool = False) -> str:
    lines: list[str] = []
    add = lines.append
    add("Voice trial review (local only; no network, no audio, no files written)")
    add("Counts are recorded counts only; no intent is inferred.")
    if len(review.files) == 1:
        add(f"Session: {_clean(review.files[0].name, 500)}")
    else:
        add("Session parts: " + ", ".join(_clean(path.name, 200) for path in review.files))
    add(f"Log lines: {review.lines} ({review.records} records, {review.malformed} malformed skipped, "
        f"{review.blank} blank)")
    listener_errors = review.engine_errors.get("listener", 0)
    if listener_errors:
        add("")
        add(f"WARNING: {listener_errors} listener error(s) recorded. Listener exceptions can lose log records, "
            "so ignored/correction counts may be incomplete.")

    add("")
    add(f"Ignored speech (recorded): {sum(review.ignored.values())}")
    for reason, count in _ordered(review.ignored):
        add(f"  {reason}: {count}")

    add("")
    add(f"Dropped speech (recorded, not acted on): {sum(review.dropped.values())}")
    for reason, count in _ordered(review.dropped):
        add(f"  {reason}: {count}")

    add("")
    add(f"Interrupts while acting (recorded): {sum(review.interrupts.values())}")
    for kind, count in _ordered(review.interrupts):
        add(f"  {kind}: {count}")
    add(f"Actions corrected while acting (recorded, correction events only): "
        f"{review.interrupts.get('correction', 0)}")
    add(f"Follow-up correction requests (recorded): {review.followup_corrections}")

    add("")
    add(f"Actions (recorded outcomes): {len(review.requests)} request(s)")
    cats: Counter[str] = Counter()
    statuses_by_cat: dict[str, Counter[str]] = defaultdict(Counter)
    latencies: dict[str, list[float]] = defaultdict(list)
    for row in review.requests.values():
        status = _status_of(row)
        category = classify_status(status)
        cats[category] += 1
        if status is not None:
            statuses_by_cat[category][status] += 1
        if row.ms is not None and status is not None:
            latencies[status].append(row.ms)
    for category in ("completed verified", "completed unverified", "completed verification unknown",
                     "failed", "stopped", "asked", "other", "no outcome recorded"):
        add(f"  {category}: {cats.get(category, 0)}")
        if category in ("failed", "other"):
            for status, count in _ordered(statuses_by_cat[category]):
                add(f"    {status}: {count}")

    add("")
    add(f"Failed steps (recorded): {sum(review.failed_steps.values())}")
    for stype, count in _ordered(review.failed_steps):
        add(f"  {stype}: {count}")
    add(f"Timeout stops (recorded): {review.timeouts}")

    add("")
    add(f"Engine errors (recorded): {sum(review.engine_errors.values())}")
    for code, count in _ordered(review.engine_errors):
        add(f"  {code}: {count}")

    add("")
    add("Latency (recorded outcome ms):")
    if latencies:
        for status in sorted(latencies, key=lambda s: (-len(latencies[s]), s)):
            values = latencies[status]
            add(f"  {status}: n={len(values)} median={_ms(statistics.median(values))} ms "
                f"mean={_ms(statistics.fmean(values))} ms max={_ms(max(values))} ms")
    else:
        add("  no outcome timings recorded")

    add("")
    if show_transcripts:
        add("Local details and transcripts (opt-in):")
        entries = review.details + review.transcripts
        if entries:
            for label, value in entries:
                add(f"  {_clean(label)}: {_clean(value)}")
        else:
            add("  none recorded")
    else:
        add("Details and transcripts: hidden by default (pass --show-transcripts to print locally)")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Summarize a Grounder Voice trial session log locally (no network, no audio, no files written).")
    parser.add_argument("path", nargs="?",
                        help="session-*.jsonl file or sessions directory (default: latest GrounderVoice session)")
    parser.add_argument("--show-transcripts", action="store_true",
                        help="print sanitized local details and recorded words to this terminal (off by default)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        files = resolve_session(args.path)
        review = analyze(files, keep_transcripts=args.show_transcripts)
    except (FileNotFoundError, OSError) as exc:
        print(f"voice_trial_review: {_clean(str(exc), 500)}", file=sys.stderr)
        return 2
    print(render(review, show_transcripts=args.show_transcripts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
