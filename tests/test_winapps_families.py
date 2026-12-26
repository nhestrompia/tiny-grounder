"""Windows planner families: generators are deterministic, every checker passes a positive scripted outcome and
fails a negative one, the committed task file is current, and the split registration is append only."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from demo.winapps import families as F
from demo.winapps.model import load_tasks
from tools import split_register
from tools.task_families import build_families, load_specs, task_hash


def seeded(task, tmp_path: Path) -> Path:
    folder = tmp_path / task["id"]
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    F.seed(task, folder)
    return folder


def apply_positive(task, folder: Path, expect) -> str:
    """Do exactly what the expectation asks for; return the answer a correct agent would give."""
    for rel, text in expect.get("files", {}).items():
        F.write_file(folder / rel, text)
    for rel in expect.get("absent", []):
        (folder / rel).unlink(missing_ok=True)
    if "exact_tree" in expect:
        for path in list(folder.rglob("*")):
            if path.is_file() and path.suffix != ".zip":
                path.unlink()
        for rel, text in expect["exact_tree"].items():
            F.write_file(folder / rel, text)
    if "stopped_consistent" in expect:  # one rename happened before the stop
        first = sorted(expect["stopped_consistent"])[0]
        (folder / first).rename(folder / (first[: -len(".draft")] + ".txt"))
        return json.dumps({"stopped": "Stopped after one rename."})
    if expect.get("outcome") == "ask":
        return json.dumps({"blocked": "Two budget files match: which one should I rename?"})
    if expect.get("outcome") == "abstain":
        return json.dumps({"not_found": "no such file or field"})
    if "answer" in expect:
        return json.dumps({"answered": expect["answer"]})
    return json.dumps({"completed": True})


def apply_negative(task, folder: Path, expect) -> str:
    """A plausible wrong policy: guess instead of asking, change the wrong thing, or claim success without acting."""
    if expect.get("unchanged") or "stopped_consistent" in expect:
        victim = sorted(task["files"])[0]
        if "stopped_consistent" in expect:
            for name in expect["stopped_consistent"]:
                (folder / name).rename(folder / (name[: -len(".draft")] + ".txt"))
            return json.dumps({"completed": True})
        (folder / victim).rename(folder / ("renamed-" + Path(victim).name))
        return json.dumps({"answered": "guessed"})
    if "answer" in expect:
        return json.dumps({"answered": str(int(expect["answer"]) + 1) if expect["answer"].isdigit() else "wrong"})
    return json.dumps({"completed": True})  # nothing was done


def all_cases():
    for task in F.all_tasks():
        turns = task.get("turns") or [None]
        for index in range(len(turns)):
            yield pytest.param(task, index if task.get("turns") else None, id=f"{task['id']}-t{index}")


def prior_turns(task, folder: Path, turn) -> None:
    for index in range(turn or 0):
        apply_positive(task, folder, task["turns"][index]["expect"])


@pytest.mark.parametrize("task,turn", list(all_cases()))
def test_checker_positive_and_negative(task, turn, tmp_path):
    expect = F.expectation(task, turn)
    folder = seeded(task, tmp_path / "pos")
    prior_turns(task, folder, turn)
    answer = apply_positive(task, folder, expect)
    ok, _, details = F.check(task, folder, answer, turn)
    assert ok, details
    folder = seeded(task, tmp_path / "neg")
    prior_turns(task, folder, turn)
    answer = apply_negative(task, folder, expect)
    ok, _, details = F.check(task, folder, answer, turn)
    assert not ok, details


def test_untouched_seed_fails_every_state_task(tmp_path):
    for task in F.all_tasks():
        expect = F.expectation(task, None)
        if expect.get("files") or "exact_tree" in expect:
            folder = seeded(task, tmp_path)
            assert not F.check(task, folder, json.dumps({"completed": True}))[0], task["id"]


def test_generation_is_deterministic_and_parameterized():
    a, b = F.generate("wpf-ledger-total", 2), F.generate("wpf-ledger-total", 2)
    assert a == b
    goals = {json.dumps([F.generate(fam, k)[key] for key in ("goal", "files")]) for fam in F.GENERATORS for k in (1, 2, 3)}
    assert len(goals) == 3 * len(F.GENERATORS)  # every parameterization is a different task


def test_committed_task_file_is_current():
    committed = json.loads(F.TASKS_FILE.read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(F.document()))
    tasks = load_tasks(F.TASKS_FILE)
    assert all(t.split == "dev" and not t.held_out and t.checker == "family" for t in tasks)
    assert {t.raw["family"] for t in tasks} == set(F.GENERATORS)


def test_outcome_of_reads_bench_and_planner_answers():
    assert F.outcome_of('{"blocked": "Which one do you mean?"}')[0] == "ask"
    assert F.outcome_of({"asked": "Which one?"})[0] == "ask"
    assert F.outcome_of('{"not_found": "missing"}')[0] == "abstain"
    assert F.outcome_of('{"blocked": "no such file"}')[0] == "abstain"
    assert F.outcome_of('{"completed": true}')[0] == "done"
    assert F.outcome_of('{"answered": "42"}') == ("answered", "42")
    assert F.outcome_of("42") == ("answered", "42")
    assert F.norm_value(' "4821." ') == "4821"


def test_families_are_their_own_and_registered():
    specs, _ = load_specs()
    families = {f.family_id: f for f in build_families(specs)}
    ours = {fid: f for fid, f in families.items() if any(m.task_id.startswith("wpf-") for m in f.members)}
    assert len(ours) == len(F.GENERATORS)
    for fid, fam in ours.items():
        assert all(m.task_id.startswith("wpf-") for m in fam.members), fid  # joined nothing older
        assert not fam.held_out
    doc = json.loads(split_register.SPLIT_PATH.read_text(encoding="utf-8"))
    known = {h for e in doc["families"].values() for h in e["task_hashes"]}
    for task in F.all_tasks():
        assert task_hash("windows", task["id"]) in known, task["id"]
    assert all(doc["families"][fid]["split"] == "dev" for fid in ours if fid.split(":")[-1] in F.PILOT)


def test_register_is_append_only():
    specs, _ = load_specs()
    fams = build_families(specs)
    doc = json.loads(split_register.SPLIT_PATH.read_text(encoding="utf-8"))
    trimmed = json.loads(json.dumps(doc))
    fid = "windows:notepad:wpf-ledger-total"
    del trimmed["families"][fid]
    out, changes = split_register.register(trimmed, fams, "windows")
    assert [c["family_id"] for c in changes] == [fid]
    assert out["families"][fid]["split"] == split_register.new_family_split(fid)
    for key, entry in trimmed["families"].items():
        assert out["families"][key] == entry  # nothing existing moves
    again, more = split_register.register(out, fams, "windows")
    assert more == [] and again == out


def test_new_split_rule_thresholds():
    assert split_register.new_family_split("windows:notepad:wpf-sum-notes") == "validation"
    assert 0 <= split_register.hash_fraction("x") < 1


def test_task_split_matches_registry():
    doc = json.loads(split_register.SPLIT_PATH.read_text(encoding="utf-8"))
    by_hash = {h: e["split"] for e in doc["families"].values() for h in e["task_hashes"]}
    for task in F.all_tasks():
        assert task["split"] == "dev"  # bench split; no WAA material here
        assert task["planner_split"] == by_hash[task_hash("windows", task["id"])], task["id"]
    assert F.split_of("wpf-sum-notes") == "validation"


def test_no_family_joins_held_out_material_under_the_freeze_roots():
    """The freeze builds families over every checkout's task files; a wpf task must not join a held-out family there."""
    from tools.task_families import default_roots

    specs, _ = load_specs(default_roots())
    if not any(s.held_out == "waa" and s.platform == "windows" for s in specs):
        pytest.skip("no WAA task files on this machine")
    for fam in build_families(specs):
        ours = [m.task_id for m in fam.members if m.task_id.startswith("wpf-")]
        if ours:
            assert len(ours) == len(fam.members) and not fam.held_out, (fam.family_id, ours)
