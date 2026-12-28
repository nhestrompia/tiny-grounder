"""The everyday benchmark: manifest integrity, split registration, answer parsing and URL matching (no VM)."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from everyday import live, tasks_def
from everyday import vm_win

REPO = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((REPO / "everyday/tasks.json").read_text(encoding="utf-8"))
TASKS = MANIFEST["tasks"]
MAC_CHECKS = {"safari_url", "dark_mode", "defaults", "volume", "file", "zip", "new_files", "reminder", "note_contains",
              "calendar_event", "clock_alarm", "clock_timer", "stickies_contains", "ax_text", "app_not_running",
              "frontmost", "file_open_by", "answer_contains", "any", "all", "answer"}
WIN_CHECKS = {"edge_url", "edge_tabs", "edge_bigger", "edge_bookmark", "reg", "volume", "file", "zip", "new_files",
              "uia_title", "uia_text", "explorer_folder", "process_absent", "answer_contains", "answer_winver", "any",
              "all", "answer"}


def test_manifest_matches_definitions():
    assert tasks_def.manifest() == MANIFEST, "run: python -m everyday.tasks_def --write"


def test_shape_and_mix():
    ids = [t["id"] for t in TASKS]
    assert len(ids) == len(set(ids)) == 100
    mix = Counter((t["platform"], t["surface"]) for t in TASKS)
    assert mix[("mac", "web")] + mix[("windows", "web")] == 45
    assert mix[("mac", "desktop")] == 30 and mix[("windows", "desktop")] == 25
    assert sum(t["checker_type"] == "judge" for t in TASKS) <= 15
    for t in TASKS:
        assert t["request"] and t["request"] == t["request"].lower(), t["id"]  # spoken style, lower case
        assert t["category"] and t["app"] and t["timeout_seconds"] >= 60 and t["max_calls"] >= 10
        if t["surface"] == "web":
            assert t["site"], t["id"]


def _types(check: dict) -> set[str]:
    out = {check["type"]}
    for sub in check.get("checks", []):
        out |= _types(sub)
    return out


@pytest.mark.parametrize("task", TASKS, ids=[t["id"] for t in TASKS])
def test_checker_types_are_implemented(task):
    known = MAC_CHECKS if task["platform"] == "mac" else WIN_CHECKS
    assert _types(task["check"]) <= known
    if task["check"]["type"] == "answer":
        assert task["check"]["answer"]["kind"] in {"contains_any", "contains_all", "number", "number_range", "fx",
                                                   "crypto", "stock", "gh_stars", "temp_c", "tz_time", "hn_top",
                                                   "bbc_top"}


def test_every_task_is_held_out_in_the_split():
    from tools.task_families import task_hash
    split = json.loads((REPO / "configs/planner-splits.json").read_text(encoding="utf-8"))
    owner = {h: e for e in split["families"].values() for h in e["task_hashes"]}
    for t in TASKS:
        platform = "web" if t["surface"] == "web" else t["platform"]
        entry = owner.get(task_hash(platform, t["id"]))
        assert entry is not None, f"{t['id']} is not registered"
        assert entry["split"] == "held_out", t["id"]


def test_numbers_and_times():
    assert live.numbers("about 41.5 million people") == [41.5e6]
    assert live.numbers("244k stars, $1,234.56") == [244e3, 1234.56]
    assert live.numbers("0,93 euros") == [0.93]
    assert live.times("It's 3:45 PM in Tokyo") == [15 * 60 + 45]
    assert live.times("15:05") == [15 * 60 + 5]
    assert live.times("around 9 am") == [9 * 60]


def test_static_answer_checks():
    assert live.check_answer({"kind": "contains_any", "any": ["buenos dias"]}, "¡Buenos días!")[0]
    assert not live.check_answer({"kind": "contains_any", "any": ["nolan"]}, "")[0]
    assert live.check_answer({"kind": "number", "value": 11.52, "abs": 0.011}, "That's $11.52.")[0]
    assert not live.check_answer({"kind": "number", "value": 11.52, "abs": 0.011}, "about 12")[0]
    assert live.check_answer({"kind": "number_range", "ranges": [[38e6, 43.5e6]]}, "roughly 41 million")[0]
    assert live.check_answer({"kind": "contains_all", "all": ["eggs", "oat milk"]}, "Eggs and oat milk")[0]


def test_url_matching():
    m = vm_win.url_matches
    assert m({"hosts": ["binance."], "any": ["doge"]}, "https://www.binance.com/en/trade/DOGE_USDT", "")
    assert not m({"not_search": True, "all": ["banana", "bread"]}, "https://duckduckgo.com/?q=banana+bread", "")
    assert m({"not_search": True, "all": ["banana", "bread"]}, "https://www.allrecipes.com/recipe/1/banana-bread/", "")
    # a consent interstitial carries the target in its query but shows nothing of it
    assert not m({"hosts": ["google."], "all": ["coffee"]},
                 "https://consent.google.com/m?continue=https://www.google.com/maps/search/coffee", "")
    assert m({"all": ["golden", "retriever"], "any": ["[?&](ia|iax)=images"]},
             "https://duckduckgo.com/?q=golden+retrievers&ia=images&iax=images", "")
    # an end-anchored pattern sees the bare URL when titles are off
    xkcd = {"hosts": ["xkcd.com"], "use_title": False, "all": [r"^https?://(www\.)?xkcd\.com/?$"]}
    assert m(xkcd, "https://xkcd.com/", "xkcd: Something")
    assert not m(xkcd, "https://xkcd.com/2000/", "")


def test_text_match_ignores_case_and_punctuation():
    for mod in (vm_win,):
        assert mod.has_text("hello world", "Hello, World!\n")
        assert mod.has_text("call mom on sunday", "Call Mom on Sunday.")
        assert not mod.has_text("hello world", "helloworld")
        assert not mod.has_text("mom", "moment")
