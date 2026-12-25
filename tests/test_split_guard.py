"""tools.split_guard: planted exact duplicates, paraphrases, parameter swaps and same-answer collisions."""
from __future__ import annotations

import json

import pytest

import tools.split_guard as split_guard
from tools.split_guard import Guard
from tools.task_families import TaskSpec, build_families

SPECS = [
    # dev
    TaskSpec("windows", "dev-regedit-create-dword", "In Registry Editor, create the key HKCU\\Software\\BenchQuartz "
             "and a DWORD value named SampleRate with data 44100.", "Registry Editor", "t"),
    TaskSpec("windows", "notepad-edit-save", "In Notepad, append the line Ledger closed to notes.txt and save it.",
             "Notepad", "t"),
    TaskSpec("web", "fixture-reviews-lowest-author", "In the customer review list, which author wrote the review "
             "with the lowest rating?", "fixture", "t", answers=("B. Kim",)),
    # validation (by the split below)
    TaskSpec("windows", "v2-explorer-count-txt", "In the open File Explorer window, count the files whose names end "
             "in .txt and report the exact number.", "File Explorer", "t", answers=("417 files",)),
    # held out benchmark
    TaskSpec("windows", "waa-fe-archive-docx", "Create a new folder named \"Archive\" in the Documents folder and "
             "move all .docx files into it.", "File Explorer", "t", held_out="waa"),
    TaskSpec("mac", "mw-dark-theme", "Change the system to dark theme.", "System Settings", "t", held_out="macosworld"),
    TaskSpec("web", "wa-7", "What is the price range of wireless earphones in the One Stop Market?",
             "webarena:shopping", "t", template="wa:shopping:159", held_out="webarena-test", answers=("$0.14 - $745.00",)),
]
SPLIT_OF = {"v2-explorer-count-txt": "validation"}


@pytest.fixture(scope="module")
def guard():
    families = build_families(SPECS)
    doc = {"families": {}}
    for fam in families:
        split = "held_out" if fam.held_out else SPLIT_OF.get(fam.members[0].task_id, "dev")
        doc["families"][fam.family_id] = {"platform": fam.platform, "split": split, "task_hashes": fam.task_hashes}
    inventory = [{"platform": "windows", "task_id": "v2-explorer-count-txt", "success": True, "answer": "418 files"}]
    return Guard(doc, SPECS, inventory)


def check(guard, **example):
    return guard.check(example)


def test_dev_examples_pass(guard):
    assert check(guard, platform="windows", task_id="dev-regedit-create-dword") == []
    assert check(guard, platform="web", task_id="fixture-reviews-lowest-author", answer="B. Kim") == []
    # a new dev-style task that resembles nothing held out
    assert check(guard, platform="windows", goal="In Services, set the Print Spooler startup type to Manual.",
                 scope="Services") == []


def test_exact_duplicates_by_id_and_by_goal(guard):
    assert check(guard, platform="windows", task_id="v2-explorer-count-txt") == ["family:validation"]
    assert check(guard, platform="windows", task_id="waa-fe-archive-docx") == ["family:held_out"]
    assert "family:held_out" in check(guard, platform="web", task_id="wa-7")
    # same goal text under a new id, and under a dev id (mislabelled)
    goal = "Change the system to dark theme."
    assert check(guard, platform="mac", task_id="new-1", goal=goal, scope="System Settings") == ["near_duplicate:held_out"]
    assert "near_duplicate:held_out" in check(guard, platform="mac", goal=goal)  # no scope: cross-scope threshold
    assert check(guard, platform="windows", task_id="notepad-edit-save", scope="File Explorer",
                 goal="Create a new folder named \"Archive\" in the Documents folder and move all .docx files into it."
                 ) == ["near_duplicate:held_out"]


def test_unknown_benchmark_prefixes_fail(guard):
    assert check(guard, platform="windows", task_id="waa-new-task", goal="something unrelated", app="notepad") == ["family:held_out"]
    assert check(guard, platform="mac", task_id="mw-new-task", app="finder") == ["family:held_out"]
    assert "family:held_out" in check(guard, platform="mac", task_id="mw-new-task")  # and missing_scope


def test_paraphrases_fail(guard):
    para = check(guard, platform="mac", goal="In System Settings > Appearance, switch the system appearance to Dark.",
                 scope="System Settings")
    assert para == ["near_duplicate:held_out"]
    wa = check(guard, platform="web", goal="Tell me the price range for wireless earphones in One Stop Market.",
               scope="webarena:shopping")
    assert wa == ["near_duplicate:held_out"]
    count = check(guard, platform="windows", goal="Count the files whose names end in .txt in the open File Explorer "
                  "window and report the exact number.", scope="File Explorer")
    assert count == ["near_duplicate:validation"]


def test_parameter_swaps_fail(guard):
    swap = check(guard, platform="windows", scope="File Explorer",
                 goal="In the open File Explorer window, count the files whose names end in .csv and report the "
                      "exact number.")
    assert swap == ["near_duplicate:validation"]
    archive = check(guard, platform="windows", scope="File Explorer",
                    goal="Create a new folder named \"Reports\" in the Desktop folder and move all .xlsx files into it.")
    assert archive == ["near_duplicate:held_out"]


def test_same_site_same_answer_fails_and_generic_answers_do_not(guard):
    assert check(guard, platform="web", scope="webarena:shopping", goal="Which band of prices do earbuds span?",
                 answer="$0.14 - $745.00") == ["same_answer:held_out"]
    # an answer seen in the inventory's successful runs of a validation family
    assert check(guard, platform="windows", scope="File Explorer", goal="Tally entries.", answer="418 files") == [
        "same_answer:validation"]
    # another site, or a generic answer, is not a collision
    assert check(guard, platform="web", scope="other.example", goal="Which band?", answer="$0.14 - $745.00") == []
    assert check(guard, platform="windows", scope="File Explorer", goal="Tally entries.", answer="yes") == []
    # a dev task keeps its own answers
    assert check(guard, platform="web", task_id="fixture-reviews-lowest-author", answer="b kim") == []


def test_unidentifiable_examples_fail(guard):
    assert check(guard, task_id="x") == ["unidentifiable"]
    assert check(guard, platform="mac") == ["unidentifiable"]


def test_goal_from_messages_and_meta(guard):
    example = {"meta": {"platform": "mac", "scope": "System Settings"},
               "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "Change the system to dark theme."}]}
    assert guard.check(example) == ["near_duplicate:held_out"]


def test_cli_exit_codes(tmp_path, monkeypatch, guard, capsys):
    monkeypatch.setattr(split_guard, "load_guard", lambda *_a, **_k: guard)
    clean = tmp_path / "clean.jsonl"
    clean.write_text(json.dumps({"platform": "windows", "task_id": "dev-regedit-create-dword"}) + "\n")
    assert split_guard.main([str(clean)]) == 0
    dirty = tmp_path / "dirty.json"
    dirty.write_text(json.dumps([{"platform": "windows", "task_id": "dev-regedit-create-dword"},
                                 {"platform": "windows", "task_id": "v2-explorer-count-txt"}]))
    report = tmp_path / "report.jsonl"
    assert split_guard.main([str(dirty), "--report", str(report)]) == 1
    lines = [json.loads(line) for line in report.read_text().splitlines()]
    assert lines == [{"index": 1, "task_id": "v2-explorer-count-txt", "problems": ["family:validation"]}]
    assert '"failing": 1' in capsys.readouterr().out


def test_unknown_task_without_scope_fails(guard):
    example = {"platform": "web", "task_id": "brand-new-task", "goal": "Find the cheapest blue kettle on the site"}
    assert "missing_scope" in guard.check(example)
    assert "missing_scope" not in guard.check({**example, "site": "shop.example.test"})
