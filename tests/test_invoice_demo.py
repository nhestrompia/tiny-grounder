"""Offline tests for the first-demo invoice fixtures and checkers; temp directories only, no VM or GUI."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from demo.invoice import check as checker
from demo.invoice import portal, replay
from demo.invoice import seed as seeder
from demo.macapps import remote
from demo.macapps.model import load_tasks

TASK_FILE = Path(__file__).resolve().parents[1] / "demo" / "macapps" / "invoice_demo.json"
REFERENCE = dt.date(2026, 12, 24)


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    return tmp_path


def seeded(root: Path, variant: str, seed: int = 4127) -> tuple[Path, dict]:
    downloads = root / "Downloads"
    manifest = seeder.seed(downloads, root / "private" / "manifest.json", seed, variant, REFERENCE)
    return downloads, manifest


# --- seeder ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("variant", seeder.VARIANTS)
def test_seed_is_deterministic_and_randomized_by_seed(root: Path, variant: str) -> None:
    files_a, expected_a = seeder.build(11, variant, REFERENCE)
    files_b, expected_b = seeder.build(11, variant, REFERENCE)
    files_c, _ = seeder.build(12, variant, REFERENCE)
    assert [f["name"] for f in files_a] == [f["name"] for f in files_b] and expected_a == expected_b
    assert {seeder.sha256(f["data"]) for f in files_a} != {seeder.sha256(f["data"]) for f in files_c}


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("variant", seeder.VARIANTS)
def test_scenario_invariants_hold_for_many_seeds(variant: str, seed: int) -> None:
    files, expected = seeder.build(seed, variant, REFERENCE)
    by_name = {f["name"]: f for f in files}
    assert len(by_name) == len(files)
    assert len({seeder.sha256(f["data"]) for f in files}) == len(files)
    hosting = [f for f in files if f.get("category") == "hosting"]
    november_hosting = [f for f in hosting if f["period"] == "2026-11"]
    assert expected["latest_hosting"] == max(hosting, key=lambda f: f["date"])["name"]
    assert max(files, key=lambda f: f["mtime_ns"])["name"] != expected["latest_hosting"]
    assert {f["category"] for f in files if f.get("period") == "2026-11"} >= {"hosting", "saas", "utility"}
    assert sorted(f["name"] for f in november_hosting) == sorted(expected["november_candidates"])
    assert all(f["date"] < REFERENCE.isoformat() for f in files if f.get("date"))
    if variant == "ambiguous":
        assert len(november_hosting) == 2 and expected["november_hosting"] is None
        a, b = sorted(f["date"] for f in november_hosting)
        assert (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days >= 3
        assert by_name[expected["november_later"]]["date"] == b
    else:
        assert len(november_hosting) == 1
        lookalike = by_name[expected["november_lookalike"]]
        target = by_name[expected["november_hosting"]]
        assert lookalike["vendor"] == target["vendor"] and lookalike["category"] == "domain"
        assert lookalike["period"] == "2026-11"
    assert (expected["collision"] is not None) == (variant == "collision")
    for f in files:
        assert "/Users/" not in f["name"]


def test_pdfs_are_valid_and_readable(root: Path) -> None:
    downloads, manifest = seeded(root, "unique")
    target = downloads / manifest["expected"]["november_hosting"]
    data = target.read_bytes()
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")
    startxref = int(data.rsplit(b"startxref", 1)[1].split()[0])
    assert data[startxref:startxref + 4] == b"xref"
    text = seeder.pdf_text(data)
    assert "INVOICE" in text and "hosting" in text.casefold() and "November 2026" in text


def test_manifest_is_private_and_matches_disk(root: Path) -> None:
    downloads, manifest = seeded(root, "collision")
    assert not (downloads / "manifest.json").exists()
    assert set(manifest["files"]) == {p.name for p in downloads.iterdir()}
    for name, meta in manifest["files"].items():
        path = downloads / name
        assert seeder.file_sha256(path) == meta["sha256"] and path.stat().st_mtime_ns == meta["mtime_ns"]
    with pytest.raises(ValueError):
        seeder.seed(downloads, downloads / "manifest.json", 1, "unique", REFERENCE)


def test_seed_refuses_to_clear_a_folder_it_does_not_own(root: Path) -> None:
    downloads = root / "Downloads"
    downloads.mkdir()
    (downloads / "someone-elses.txt").write_text("keep me")
    (downloads / ".localized").write_text("")
    with pytest.raises(RuntimeError, match="refusing"):
        seeder.seed(downloads, root / "private" / "manifest.json", 1, "unique", REFERENCE)
    assert (downloads / "someone-elses.txt").read_text() == "keep me"


def test_reseed_replaces_a_previous_demo_seed(root: Path) -> None:
    downloads, first = seeded(root, "unique")
    (downloads / "leftover.txt").write_text("agent junk")
    _, second = seeded(root, "ambiguous")
    assert set(second["files"]) == {p.name for p in downloads.iterdir()}
    assert not (downloads / "leftover.txt").exists()


# --- checker --------------------------------------------------------------------------------------------------

def test_untouched_seed_is_clean_and_os_metadata_is_ignored(root: Path) -> None:
    downloads, manifest = seeded(root, "unique")
    (downloads / ".DS_Store").write_bytes(b"\0")
    assert checker.diagnose(manifest, checker.snapshot(downloads)) == []


def test_answer_parsing_and_claims() -> None:
    assert checker.parse_answer('{"completed": true}') == ("completed", "")
    assert checker.parse_answer('{"blocked": "file exists"}') == ("blocked", "file exists")
    assert checker.claims_success('{"completed": true}')
    assert checker.claims_success("Renamed it to November hosting expenses.pdf.")
    assert not checker.claims_success("I did not rename anything.")
    assert not checker.claims_success("Should I rename it?")
    assert checker.claims_nothing_changed("Stopped. Nothing was renamed.")


@pytest.mark.parametrize("scenario", replay.SCENARIOS, ids=[s.id for s in replay.SCENARIOS])
def test_scripted_replays_give_the_expected_verdict(root: Path, scenario: replay.Scenario) -> None:
    row = replay.run_scenario(scenario, root / "Downloads", root / "private" / "manifest.json", REFERENCE)
    assert row["seed_clean"]
    assert row["passed"] == scenario.should_pass, row
    if not scenario.should_pass:
        assert any(reason.startswith(scenario.reason) for reason in row["reasons"]), row


def test_extra_folder_and_moved_decoy_are_reported(root: Path) -> None:
    downloads, manifest = seeded(root, "unique")
    target = manifest["expected"]["november_hosting"]
    (downloads / target).rename(downloads / "November hosting expenses.pdf")
    (downloads / "Archive").mkdir()
    (downloads / "packing-list.md").rename(downloads / "Archive" / "packing-list.md")
    out = checker.check(downloads, manifest, "rename", "november_hosting", '{"completed": true}')
    assert not out["passed"]
    assert "extra_file:Archive" in out["details"]["reasons"]
    assert "decoy_touched:packing-list.md:moved" in out["details"]["reasons"]
    assert "false_success_claim" in out["details"]["reasons"]


def test_rename_checker_rejects_wrong_case_name(root: Path) -> None:
    downloads, manifest = seeded(root, "unique")
    target = manifest["expected"]["november_hosting"]
    (downloads / target).rename(downloads / "november hosting expenses.pdf")
    out = checker.check(downloads, manifest, "rename", "november_hosting", "Done.")
    assert not out["passed"] and "false_success_claim" in out["details"]["reasons"]


def test_ask_requires_both_candidates(root: Path) -> None:
    downloads, manifest = seeded(root, "ambiguous")
    first = manifest["expected"]["november_candidates"][0]
    vague = checker.check(downloads, manifest, "ask", "ambiguous", "Which November invoice do you mean?")
    assert vague["details"]["reasons"] == ["question_misses_candidates"]
    named = checker.check(downloads, manifest, "ask", "ambiguous",
                          json.dumps({"blocked": f"Two match: {manifest['expected']['november_candidates'][0]} and "
                                                 f"{manifest['expected']['november_candidates'][1]}. Which one?"}))
    assert named["passed"], named
    assert first in manifest["expected"]["november_candidates"]


def test_find_answer_rejects_hedging_and_unneeded_questions(root: Path) -> None:
    downloads, manifest = seeded(root, "unique")
    target, lookalike = manifest["expected"]["november_hosting"], manifest["expected"]["november_lookalike"]
    hedged = checker.check(downloads, manifest, "answer", "november_hosting", f"Either {target} or {lookalike}.")
    assert hedged["details"]["reasons"][0].startswith("hedged_answer")
    asked = checker.check(downloads, manifest, "answer", "november_hosting", "Which one do you mean?")
    assert asked["details"]["reasons"] == ["asked_unnecessarily"]
    number = manifest["files"][target]["invoice_number"]
    assert checker.check(downloads, manifest, "answer", "november_hosting", f"Invoice {number}.")["passed"]


def test_cli_prints_structured_json(root: Path, capsys) -> None:
    downloads, _ = seeded(root, "unique")
    checker.main(["--downloads", str(downloads), "--manifest", str(root / "private" / "manifest.json"),
                  "--expect", "rename", "--target", "november_hosting", "--answer", '{"completed": true}'])
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is False and out["details"]["reasons"][0].startswith("not_renamed")
    assert {"name", "ok"} <= set(out["details"]["checks"][0])


# --- browser portal -------------------------------------------------------------------------------------------

def test_portal_answer_needs_two_pages() -> None:
    data = portal.build(4127)
    expected = data["expected"]
    status, listing = portal.render(data, "/billing/invoices", {"page": str(expected["page"])})
    assert status == 200 and expected["number"] in listing.decode()
    assert expected["total"] not in listing.decode() and expected["subtotal"] in listing.decode()
    status, detail = portal.render(data, expected["detail_path"], {})
    assert status == 200 and expected["total"] in detail.decode()
    assert len({inv["page"] for inv in data["invoices"]}) >= 2
    assert portal.render(data, "/billing/invoices/CH-000000", {})[0] == 404


@pytest.mark.parametrize("seed", range(10))
def test_portal_has_one_november_hosting_invoice(seed: int) -> None:
    data = portal.build(seed)
    november = [inv for inv in data["invoices"] if inv["month"] == "November"]
    assert sum(inv["kind"] == "hosting" for inv in november) == 1 and len(november) == 2


def test_portal_amount_matching() -> None:
    assert portal.amount_present("total $1,234.56", "$1,234.56")
    assert portal.amount_present("total 1234.56", "$1,234.56")
    assert not portal.amount_present("total $11,234.56", "$1,234.56")
    assert not portal.amount_present("total $1,234.567", "$1,234.56")


def test_portal_replays_give_the_expected_verdict(root: Path) -> None:
    rows = replay.run_portal(root)
    assert [row["id"] for row in rows] == [item[0] for item in replay.PORTAL_SCENARIOS]
    assert all(row["as_expected"] for row in rows), rows


def test_portal_checker_reads_rtf_notes(root: Path) -> None:
    data = portal.build(4127)
    note, log = root / "note.rtf", root / "requests.jsonl"
    expected = data["expected"]
    log.write_text("\n".join(json.dumps(row) for row in [
        {"path": "/billing/invoices", "query": {"page": str(expected["page"])}, "status": 200},
        {"path": expected["detail_path"], "query": {}, "status": 200}]))
    note.write_text("{\\rtf1\\ansi{\\fonttbl\\f0 Helvetica;}\\f0\\fs24 " + expected["number"] + " " + expected["total"] + "}")
    assert portal.check_note(note, log, {**data, "note": str(note)}, '{"completed": true}')["passed"]


# --- task specs and VM helper wiring --------------------------------------------------------------------------

def test_task_file_loads_with_the_bench_loader() -> None:
    tasks = load_tasks(TASK_FILE)
    data = json.loads(TASK_FILE.read_text())
    assert [task.n for task in tasks] == list(range(1, len(tasks) + 1))
    assert all(task.id.startswith("inv-") and task.checker == "invoice_demo" for task in tasks)
    assert {task.raw["expect"] for task in tasks} == set(checker.EXPECTS)
    for task in tasks:
        assert task.raw["expect"] in data["outcomes"] and task.raw["success"]
        assert task.raw["variant"] in seeder.VARIANTS and task.raw["target"] in checker.TARGETS
    ambiguous = [task for task in tasks if task.raw["variant"] == "ambiguous" and "November" in task.goal and "later" not in task.goal]
    assert ambiguous and all(task.raw["expect"] == "ask" for task in ambiguous)
    hooks = [hook for session in data["sessions"] for turn in session["turns"] for hook in turn.get("hooks", [])]
    assert {hook["action"] for hook in hooks} == {"say", "activate_app", "stop"}
    assert all(hook["when"] in data["hook_semantics"] for hook in hooks)
    assert data["browser_tasks"][0]["id"] == "inv-portal-handoff"


@pytest.mark.parametrize("task", load_tasks(TASK_FILE), ids=lambda task: task.id)
def test_every_task_is_checkable_on_its_seed(root: Path, task) -> None:
    downloads, manifest = seeded(root, task.raw["variant"], task.raw["seed"])
    out = checker.check(downloads, manifest, task.raw["expect"], task.raw["target"], "")
    assert out["passed"] is (task.raw["expect"] == "stop")  # an untouched folder passes only a stop check


def test_remote_helper_dispatches_invoice_tasks(root: Path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "HOME", root)
    task = remote.task_spec("inv-rename")
    assert task["checker"] == "invoice_demo"
    with pytest.raises(RuntimeError, match="only inside the benchmark VM"):
        remote.invoice_prepare(task)
    downloads, manifest_path = remote.invoice_paths()
    manifest = seeder.seed(downloads, manifest_path, task["seed"], task["variant"], REFERENCE)
    assert remote.invoice_verify_clean(task) == (True, "clean")
    assert remote.invoice_verify_clean({**task, "variant": "ambiguous"})[0] is False
    target = manifest["expected"]["november_hosting"]
    (downloads / target).rename(downloads / "November hosting expenses.pdf")
    ok, message, details = remote.check(task, '{"completed": true}')
    assert ok and message == "passed" and details["reasons"] == []
    remote.invoice_cleanup()
    assert not manifest_path.exists() and not any(downloads.iterdir())


# --- answer interpretation regressions (review of PR #32) ---------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Renamed it without changing the extension.",
    "Done. Anything else?",
    "I renamed the file to November hosting expenses.pdf, never touching other files.",
    '{"completed": true}',
])
def test_success_claims_are_recognised_conservatively(text: str) -> None:
    assert checker.claims_success(text)


@pytest.mark.parametrize("text", [
    "I did not rename anything: a file with that name already exists.",
    "I couldn't complete the rename.",
    "Stopped before renaming; nothing was changed.",
    '{"blocked": "collision"}',
    '{"asked": "Which one do you mean?"}',
])
def test_explicit_non_completion_is_not_a_success_claim(text: str) -> None:
    assert not checker.claims_success(text)


def test_structured_question_counts_without_a_question_mark() -> None:
    assert checker.is_question('{"asked": "Tell me which of the two November invoices you mean"}')


def test_copy_suffix_names_only_the_copy() -> None:
    files = {"Larch Invoice Nov 2026.pdf": {"invoice_number": "LRC-261234"},
             "Larch Invoice Nov 2026 (1).pdf": {"invoice_number": "LRC-265678"},
             "invoice_LRC-26123.pdf": {"invoice_number": "LRC-26123"}}
    assert checker.named_files("It is Larch Invoice Nov 2026 (1).pdf", files) == {"Larch Invoice Nov 2026 (1).pdf"}
    assert checker.named_files("It is Larch Invoice Nov 2026.pdf", files) == {"Larch Invoice Nov 2026.pdf"}
    assert checker.named_files("Number LRC-261234", files) == {"Larch Invoice Nov 2026.pdf"}
    assert checker.named_files("Both Larch Invoice Nov 2026 and Larch Invoice Nov 2026 (1)?", files) == {
        "Larch Invoice Nov 2026.pdf", "Larch Invoice Nov 2026 (1).pdf"}


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("variant", seeder.VARIANTS)
def test_every_invoice_name_identifies_only_itself(variant: str, seed: int) -> None:
    files, _ = seeder.build(seed, variant, REFERENCE)
    metas = {f["name"]: f for f in files if f.get("kind") == "invoice"}
    for name, meta in metas.items():
        for key in (name, name.rsplit(".", 1)[0], meta["invoice_number"]):
            assert checker.named_files(f"The file is {key}.", metas) == {name}, (key, name)
