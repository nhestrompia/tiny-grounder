"""The everyday benchmark: manifest integrity, split registration, answer parsing and URL matching (no VM)."""
from __future__ import annotations

import json
import subprocess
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
              "uia_title", "uia_text", "process_cmdline", "power_display_timeout", "explorer_folder", "process_absent", "answer_contains", "answer_winver", "any",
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


def test_registry_code_never_recreates_an_existing_key():
    """New-Item -Force on a registry path recreates the key and drops every value in it (it once wiped Personalize)."""
    import inspect
    src = inspect.getsource(vm_win)
    for line in src.splitlines():
        code = line.split("#", 1)[0]
        if "New-Item" in code and "-Force" in code:
            assert "-ItemType Directory" in code, f"New-Item -Force outside a directory create: {line.strip()}"


def test_registry_writes_export_first_and_restore_imports(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(vm_win, "REGBACKUP", tmp_path)
    monkeypatch.setattr(vm_win, "reg_key_exists", lambda path: True)
    monkeypatch.setattr(vm_win, "ps", lambda script, timeout=60: calls.append(("ps", script)) or
                        subprocess.CompletedProcess([], 0, "", ""))

    def fake_run(args, **kw):
        calls.append(tuple(args[:2]))
        if args[:2] == ["reg", "export"]:
            Path(args[3]).write_text("export", encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(vm_win.subprocess, "run", fake_run)
    vm_win.reg_set(vm_win.HKCU_THEME, "AppsUseLightTheme", 0)
    assert calls[0] == ("reg", "export") and calls[1][0] == "ps"
    assert "New-Item -Path" in calls[1][1] and "Test-Path" in calls[1][1] and "-Force" not in calls[1][1]

    # restore: a wrong value is put back by importing the baseline export, after a pre-write export
    state = {"AppsUseLightTheme": 0}
    want = {name: v for _, name, v in vm_win.BASELINE_REG}
    monkeypatch.setattr(vm_win, "reg_get", lambda path, name: state.get(name, want[name]))
    monkeypatch.setattr(vm_win, "broadcast_settings", lambda: None)
    monkeypatch.setattr(vm_win, "power_display_timeout", lambda: dict(vm_win.BASELINE_POWER))
    vm_win.reg_baseline_file(vm_win.HKCU_THEME).write_text("baseline", encoding="utf-8")
    calls.clear()

    def import_run(args, **kw):
        calls.append(tuple(args[:2]))
        if args[:2] == ["reg", "export"]:
            Path(args[3]).write_text("export", encoding="utf-8")
        if args[:2] == ["reg", "import"]:
            state.clear()
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(vm_win.subprocess, "run", import_run)
    assert vm_win.restore_baseline() == ["AppsUseLightTheme"]
    assert calls == [("reg", "export"), ("reg", "import")]


def test_record_path_matches_the_demo_record_name():
    from everyday.bench import record_path
    out = Path("runs/x/win")
    assert record_path(out, "claude:claude-haiku-5-5", "ev-a").name == "claude-claude-haiku-5-5__tiny-grounder__ev-a__0.json"
    assert record_path(out, "planner:skills-e2b", "ev-a").name == "planner-skills-e2b__tiny-grounder__ev-a__0.json"


def test_a_key_absent_at_baseline_is_restored_by_removing_values(monkeypatch, tmp_path):
    monkeypatch.setattr(vm_win, "REGBACKUP", tmp_path)
    monkeypatch.setattr(vm_win, "reg_key_exists", lambda path: path != vm_win.HKCU_ACCESS)
    state = {"CursorSize": 3}
    want = {name: v for _, name, v in vm_win.BASELINE_REG}
    monkeypatch.setattr(vm_win, "reg_get", lambda path, name: state.get(name, want[name]))
    removed = []
    monkeypatch.setattr(vm_win, "ps", lambda script, timeout=60: (removed.append(script), state.pop("CursorSize", None))
                        and subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(vm_win, "apply_cursors", lambda: None)
    monkeypatch.setattr(vm_win, "broadcast_settings", lambda: None)
    monkeypatch.setattr(vm_win, "power_display_timeout", lambda: dict(vm_win.BASELINE_POWER))
    vm_win.reg_baseline_file(vm_win.HKCU_ACCESS).with_suffix(".absent").write_text("absent", encoding="utf-8")
    assert vm_win.restore_baseline() == ["CursorSize"]
    assert any("Remove-ItemProperty" in s and "CursorSize" in s for s in removed)
    assert list(tmp_path.glob("*.absent"))  # the pre-write backup of an absent key is a marker, not an export


# ------------------------------------------------------------------ infra failures are never agent FAILs

def _fake_runner(monkeypatch, tmp_path, outcomes):
    import contextlib
    from everyday import bench
    monkeypatch.setattr(bench, "VMLock", lambda *a, **k: contextlib.nullcontext())
    calls = {"deploy": 0, "run": 0}

    class Host:
        def deploy(self):
            calls["deploy"] += 1
            outcome = outcomes[min(calls["deploy"], len(outcomes)) - 1]
            if isinstance(outcome, Exception):
                raise outcome

    def run_attempt(agent, task, host, out):
        calls["run"] += 1
        record = dict(outcomes[min(calls["deploy"], len(outcomes)) - 1])
        path = bench.record_path(out, agent, task["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record))
        return record
    monkeypatch.setattr(bench, "run_attempt", run_attempt)
    task = {"id": "ev-win-x", "platform": "windows", "surface": "desktop", "request": "do x"}
    return bench, Host(), task, calls


def test_transport_error_on_deploy_is_retried_then_scored(monkeypatch, tmp_path):
    ok = {"task_id": "ev-win-x", "success": False, "valid": True, "checker_message": "no window matched"}
    bench, host, task, calls = _fake_runner(monkeypatch, tmp_path, [RuntimeError("scp: Connection closed"), ok])
    waits = []
    rec = bench.attempt_with_backoff("planner:skills-e2b", task, host, tmp_path, tmp_path / "l", sleep=waits.append)
    assert rec["valid"] and calls == {"deploy": 2, "run": 1} and waits == [bench.TASK_BACKOFF]


def test_transport_error_every_try_writes_an_invalid_infra_record(monkeypatch, tmp_path):
    bench, host, task, calls = _fake_runner(monkeypatch, tmp_path, [RuntimeError("scp: Connection closed")])
    waits = []
    rec = bench.attempt_with_backoff("planner:skills-e2b", task, host, tmp_path, tmp_path / "l", tries=3,
                                     sleep=waits.append)
    assert rec["valid"] is False and rec["success"] is False and rec["invalid_reason"].startswith("infra:")
    assert waits == [bench.TASK_BACKOFF, bench.TASK_BACKOFF * 2] and calls["run"] == 0
    saved = json.loads(bench.record_path(tmp_path, "planner:skills-e2b", "ev-win-x").read_text())
    assert saved["invalid_reason"].startswith(bench.RERUN_REASONS)


def test_a_failed_attempt_that_hit_a_transport_error_is_invalid_not_fail(monkeypatch, tmp_path):
    hit = {"task_id": "ev-win-x", "success": False, "valid": True, "agent_error": "ssh: connect to host 1.2.3.4 port 22"}
    bench, host, task, _ = _fake_runner(monkeypatch, tmp_path, [hit])
    rec = bench.attempt_with_backoff("planner:skills-e2b", task, host, tmp_path, tmp_path / "l", sleep=lambda s: None)
    assert rec["valid"] is False and rec["invalid_reason"] == "infra: ssh: connect to host"


def test_a_passing_attempt_stays_a_pass_even_with_a_retried_transport_blip(monkeypatch, tmp_path):
    good = {"task_id": "ev-win-x", "success": True, "valid": True, "agent_error": "Broken pipe"}
    bench, host, task, _ = _fake_runner(monkeypatch, tmp_path, [good])
    rec = bench.attempt_with_backoff("planner:skills-e2b", task, host, tmp_path, tmp_path / "l", sleep=lambda s: None)
    assert rec["success"] and rec["valid"]


def test_report_counts_infra_records_as_invalid_not_fail():
    from everyday.report import outcome
    assert outcome({"success": False, "valid": False, "invalid_reason": "infra: scp: Connection closed"}) == "invalid"


def test_runner_stops_when_the_vm_is_down_instead_of_writing_invalid_records():
    from everyday import bench
    assert bench.wait_reachable(object(), 0, sleep=lambda s: None, check=lambda h: False) is False
    waits = []
    assert bench.wait_reachable(object(), 5, sleep=waits.append, check=lambda h: True) is True and waits == []


def test_agent_map_picks_the_most_specific_agent_per_task(tmp_path):
    from everyday import bench
    task = {"id": "ev-win-x", "platform": "windows", "surface": "desktop"}
    assert bench.agent_for(task, "claude:claude-haiku-5-5", {}) == "claude:claude-haiku-5-5"
    m = {"*": "planner:skills-e2b", "windows:desktop": "planner:planner/configs/voice.toml", "ev-win-x": "claude:m"}
    assert bench.agent_for(task, "", m) == "claude:m"
    del m["ev-win-x"]
    assert bench.agent_for(task, "", m) == "planner:planner/configs/voice.toml"
    with pytest.raises(SystemExit):
        bench.agent_for(task, "", {})
    path = tmp_path / "map.json"
    path.write_text(json.dumps({"*": ""}))
    with pytest.raises(SystemExit):
        bench.load_agent_map(str(path))
