"""Check the four TinyGrounder rows in README at 086bd194 against dedicated run directories.

Run with python -m tools.readme_bench OUT. Never omit failures or average per-run medians.
Published figures are conservative limits, not the original unrounded aggregates.
Per-attempt wall times are recorded to one decimal place by the harness.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import mean, median
from typing import NamedTuple

from demo.scoreboard import join_official_scores, load_attempt_records, read_scores, validate_expected_attempts


AGENT = "claude:claude-haiku-5-5"
TASKS = {
    "web": "wa-387 wa-149 wa-282 wa-300 wa-273 wa-284 wa-210 wa-213 wa-202 wa-704 wa-705",
    "mac": (
        "finder-rename-file textedit-save-rtf calculator-add notes-append-line reminders-add-dated "
        "calendar-create-event finder-icon-view preview-arrow-markup settings-read-version textedit-nondefault-font "
        "textedit-line-to-note finder-context-duplicate finder-search-select textedit-preferences-plain "
        "clock-create-alarm fontbook-create-collection reminder-priority-note calendar-event-location "
        "libreoffice-writer-save-odt systemsettings-key-repeat shortcuts-create-empty finder-copy-three-windows "
        "preview-flip-horizontal textedit-open-read stickies-replace-note vlc-open-nested-pause"
    ),
    "world": (
        "mw-accent-red mw-dark-theme mw-dock-autohide mw-minimize-scale mw-zoom-shortcuts mw-hover-text "
        "mw-volume-half mw-mute mw-system-report mw-calc-160x9 mw-calc-3-minus-5x2 mw-calc-car-catch-up "
        "mw-reminders-list-shopping mw-reminder-complete-call-him mw-reminder-easter-egg mw-diskutility-empty-image "
        "mw-chess-board-metal mw-finder-unzip mw-finder-move-zip-desktop mw-finder-tag-blue-red "
        "mw-finder-delete-zip-permanently mw-finder-column-view mw-finder-flatten-subfolders mw-finder-delete-french "
        "mw-textedit-empty-japanese mw-finder-sort-documents-images mw-notes-my-journey mw-notes-grocery-list "
        "mw-todo-file-to-reminders"
    ),
    "win": (
        "v2-calc-to-notepad v2-count-write-note v2-explorer-copy-two v2-explorer-copy-create-two "
        "v2-explorer-count-txt v2-explorer-deep-rename v2-explorer-move-three v2-notepad-code-rename "
        "v2-notepad-merge-lines v2-taskmgr-end-worker v2-regedit-create-value v2-eventviewer-event-id "
        "v2-7zip-extract-nested v2-vlc-two-prefs v2-libreoffice-calc-sum v2-notepad-saveas-nested "
        "v2-paint-resize-canvas dev-services-startup-type dev-services-status-report dev-regedit-create-dword "
        "dev-vlc-playlist-tree"
    ),
}
REPEATS = {"web": 3, "mac": 3, "world": 2, "win": 2}
WEB_SETTINGS = {
    "config": "grounder-mcp", "ranker": "grounder", "grounder_answer_format": "off",
    "grounder_binder": "none", "grounder_context": "off",
}


class Metrics(NamedTuple):
    successes: int
    median_seconds: float
    mean_usd: float
    mean_inputs: float
    mean_calls: float


BASELINES = {
    "web": Metrics(27, 22.7, 0.0060, 135_000, 8.7),
    "mac": Metrics(78, 11.9, 0.0042, 101_000, 8.4),
    "world": Metrics(56, 10.5, 0.0054, 167_000, 11.0),
    "win": Metrics(41, 25.8, 0.0062, 209_000, 16.6),
}


def load_suite(root: Path, suite: str) -> list[dict]:
    if suite != "web":
        with (root / suite / "results.jsonl").open(encoding="utf-8") as results:
            return [json.loads(line) for line in results if line.strip()]
    records = []
    for repeat in range(REPEATS[suite]):
        path = root / f"web-{repeat + 1}"
        scores = read_scores(path / "scores.jsonl")
        for record in join_official_scores(load_attempt_records(path), scores):
            score = scores[record["_run_id"]]
            identity = (record["task_id"], record["agent"], record["arm"])
            if (not score.get("launch_id") or type(record["repeat"]) is not int or record["repeat"] != 0
                    or (score["task"], score["agent"], score["arm"]) != identity):
                raise ValueError(f"mismatched official attempt {record['_run_id']}")
            if (score.get("har") is not True or record.get("replay") is not False
                    or any(record.get(k) != v for k, v in WEB_SETTINGS.items())):
                raise ValueError(f"missing HAR or incompatible run settings for {record['_run_id']}")
            records.append(dict(record, repeat=repeat))
    return records


def measure(suite: str, rows: list[dict]) -> Metrics:
    tasks = TASKS[suite].split()
    arm = "grounder" if suite == "web" else "tiny-grounder"
    expected = len(tasks) * REPEATS[suite]
    if len(rows) != expected:
        raise ValueError(f"expected {expected} attempts, found {len(rows)}")
    validate_expected_attempts(rows, tasks, [AGENT], [arm], REPEATS[suite])
    launches = set()
    for row in rows:
        if not isinstance(row.get("launch_id"), str) or not row["launch_id"].strip() or row["launch_id"] in launches:
            raise ValueError("missing or reused launch id")
        launches.add(row["launch_id"])
        if (row.get("mcp_ready") is not True or row.get("valid", suite == "web") is not True or row.get("usage_incomplete")
                or type(row.get("success")) is not bool or type(row.get("repeat")) is not int
                or row.get("model") != AGENT.split(":")[1]):
            raise ValueError(f"invalid attempt {row['launch_id']}")
        if row.get("foreign_tools"):
            raise ValueError(f"attempt used tools outside the benchmark arm: {row['launch_id']}")
        if suite != "web" and row["success"] and (
            row.get("checker_ok") is not True or row.get("done_called") is not True
            or row.get("timed_out") is not False or row.get("policy_violations") or row.get("agent_error")
        ):
            raise ValueError(f"unverified success {row['launch_id']}")
        if any(type(row.get(key)) is not int for key in ("input_tokens", "tool_calls")):
            raise ValueError(f"invalid token or call count for {row['launch_id']}")
        for key in ("wall_seconds", "cost_usd", "input_tokens", "tool_calls"):
            value = row.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or (not value and key != "tool_calls"):
                raise ValueError(f"invalid {key} for {row['launch_id']}")
    return Metrics(sum(row["success"] for row in rows), median(row["wall_seconds"] for row in rows),
                   mean(row["cost_usd"] for row in rows), mean(row["input_tokens"] for row in rows),
                   mean(row["tool_calls"] for row in rows))


def missed_limits(suite: str, result: Metrics) -> list[str]:
    # Compare unrounded observations with the published limits. Display rounding must not hide a miss.
    baseline = BASELINES[suite]
    return [key for key, actual, limit in zip(Metrics._fields, result, baseline, strict=True)
            if (actual < limit if key == "successes" else actual > limit)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    passed = True
    for suite in TASKS:
        try:
            rows = load_suite(args.out, suite)
            metrics = measure(suite, rows)
            misses = missed_limits(suite, metrics)
            print(json.dumps(dict(suite=suite, attempts=len(rows), **metrics._asdict(), missed_published_limits=misses)))
            passed &= not misses
        except (OSError, KeyError, TypeError, ValueError) as exc:
            print(json.dumps(dict(suite=suite, incomplete=str(exc))))
            passed = False
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
