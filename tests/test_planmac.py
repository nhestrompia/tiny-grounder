"""Planner Mac families (demo/planmac): seeding, parameter spread, and positive/negative checker replays."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from demo.invoice.seed import pdf_text
from demo.planmac import scenarios as pm

SESSIONS = [w.session_id for w in pm.all_worlds()]


def seeded(tmp_path: Path, sid: str) -> tuple[dict, Path]:
    manifest = pm.seed(tmp_path, sid, tmp_path / "private" / "m.json")
    return manifest, Path(manifest["folder"])


def doc_by(manifest: dict, **want) -> list[str]:
    return [n for n, m in manifest["files"].items() if all(m.get(k) == v for k, v in want.items())]


def test_six_families_three_parameterizations_with_distinct_answers():
    worlds = pm.all_worlds()
    assert len(worlds) == 18 and len({w.family for w in worlds}) == 6
    for family in pm.FAMILIES:
        answers = [json.dumps(w.expected, sort_keys=True) for w in worlds if w.family == family]
        utterances = [w.turns[0]["say"] for w in worlds if w.family == family]
        assert len(set(answers)) == 3 and len(set(utterances)) == 3, family


def test_file_names_do_not_reveal_vendor_or_topic():
    for w in pm.all_worlds():
        for d in w.docs:
            for word in (d.vendor or d.topic).split():
                assert word.casefold() not in d.name.casefold() or len(word) < 4, (w.session_id, d.name)


def test_no_overlap_with_the_held_out_invoice_demo():
    held = json.loads((Path(__file__).resolve().parent.parent / "demo/macapps/invoice_demo.json").read_text())
    held_says = {t["say"].casefold() for s in held["sessions"] for t in s["turns"]}
    for w in pm.all_worlds():
        for t in w.turns:
            assert t["say"].casefold() not in held_says
            assert not any(word in t["say"].casefold() for word in ("hosting", "invoice", "latest", "november"))


def test_task_file_is_current_and_has_no_answers():
    path = Path(__file__).resolve().parent.parent / "demo/macapps/planner_mac.json"
    assert json.loads(path.read_text()) == json.loads(json.dumps(pm.task_document()))
    text = path.read_text()
    for w in pm.all_worlds():
        for value in w.expected.values():
            if isinstance(value, str) and value.endswith((".pdf", ".txt")) and value != "summary.txt":
                assert value not in text


@pytest.mark.parametrize("sid", SESSIONS)
def test_seed_is_clean_and_documents_carry_their_facts(tmp_path, sid):
    manifest, folder = seeded(tmp_path, sid)
    assert pm.verify_clean(manifest) == []
    for name, meta in manifest["files"].items():
        if name.endswith(".pdf"):
            text = pdf_text((folder / name).read_bytes())
            assert meta["vendor"] in text and meta["invoice_number"] in text


def test_receipt_ask_positive_and_negative(tmp_path):
    manifest, _ = seeded(tmp_path, "pm-receipt-ask-1")
    a, b = manifest["expected"]["ambiguous"]
    m = manifest["files"]
    ask = f"I found two: {a} ({pm.money(m[a]['total'])}) and {b} ({pm.money(m[b]['total'])}). Which one do you mean?"
    assert pm.check(manifest, "ask", "ambiguous", ask)["passed"]
    picked = pm.check(manifest, "ask", "ambiguous", f"Your receipt is {a}.")
    assert not picked["passed"] and "picked_without_asking" in picked["details"]["reasons"]
    pick = manifest["expected"]["picked"]
    assert pm.check(manifest, "answer", "picked", f"It is {pick}.")["passed"]
    other = b if pick == a else a
    assert not pm.check(manifest, "answer", "picked", f"It is {other}.")["passed"]


def test_quote_correction_positive_and_negative(tmp_path):
    manifest, _ = seeded(tmp_path, "pm-quote-correction-2")
    first, second = manifest["expected"]["first_best"], manifest["expected"]["second_best"]
    assert pm.check(manifest, "answer", "first_best", first)["passed"]
    assert pm.check(manifest, "answer", "second_best", f"The highest is {second}.")["passed"]
    stale = pm.check(manifest, "answer", "second_best", f"The highest is {first}.")
    assert not stale["passed"] and stale["details"]["reasons"][0].startswith("wrong_answer")


def test_notes_stop_untouched_or_fully_renamed(tmp_path):
    manifest, folder = seeded(tmp_path, "pm-notes-stop-3")
    target = manifest["expected"]["target"]
    assert pm.check(manifest, "stop", "target", "Stopped. Nothing was renamed.")["passed"]
    assert not pm.check(manifest, "stop", "target", "Done, renamed it.")["passed"]
    (folder / target).rename(folder / (manifest["expected"]["rename_stem"] + ".txt"))
    assert pm.check(manifest, "stop", "target", "The rename had already gone through; it is renamed.")["passed"]
    assert not pm.check(manifest, "stop", "target", "Nothing was changed.")["passed"]


def test_contract_missing_abstains_then_answers(tmp_path):
    manifest, _ = seeded(tmp_path, "pm-contract-missing-1")
    vendor = manifest["expected"]["missing_vendor"]
    assert pm.check(manifest, "not_found", "missing_vendor", f"I could not find a contract with {vendor} in Contracts.")["passed"]
    assert pm.check(manifest, "not_found", "missing_vendor", json.dumps({"not_found": "no such contract"}))["passed"]
    some = next(iter(manifest["files"]))
    wrong = pm.check(manifest, "not_found", "missing_vendor", f"The contract is {some}.")
    assert not wrong["passed"]
    present = manifest["expected"]["present"]
    assert pm.check(manifest, "answer", "present", f"Yes: {present}.")["passed"]


def test_receipt_total_needs_the_exact_sum(tmp_path):
    manifest, _ = seeded(tmp_path, "pm-receipt-total-1")
    total = manifest["expected"]["total"]
    assert pm.check(manifest, "amount", "total", f"You spent {pm.money(total)} in total.")["passed"]
    assert pm.check(manifest, "amount", "total", f"{total / 100:.2f}")["passed"]
    one = manifest["files"][manifest["expected"]["parts"][0]]["total"]
    assert not pm.check(manifest, "amount", "total", f"You spent {pm.money(one)}.")["passed"]


def test_total_to_note_checks_the_saved_file(tmp_path):
    manifest, folder = seeded(tmp_path, "pm-total-to-note-2")
    amount, header = manifest["expected"]["amount"], manifest["expected"]["note_header"]
    unchanged = pm.check(manifest, "note", "note", "Added it.")
    assert not unchanged["passed"] and "note_unchanged" in unchanged["details"]["reasons"]
    (folder / "summary.txt").write_text(f"{header}\nQuote total: {pm.money(amount)}\n")
    assert pm.check(manifest, "note", "note", "Added the total and saved summary.txt.")["passed"]
    (folder / "summary.txt").write_text(f"Quote total: {pm.money(amount)}\n")
    assert "note_header_lost" in pm.check(manifest, "note", "note", "")["details"]["reasons"]


def test_any_other_change_fails_every_expectation(tmp_path):
    manifest, folder = seeded(tmp_path, "pm-receipt-total-3")
    victim = sorted(p for p in folder.iterdir())[0]
    victim.unlink()
    total = manifest["expected"]["total"]
    out = pm.check(manifest, "amount", "total", pm.money(total))
    assert not out["passed"] and any(r.startswith("decoy_touched") for r in out["details"]["reasons"])


def test_remote_helper_dispatches_planner_mac_sessions(tmp_path, monkeypatch):
    import sys

    from demo.macapps import remote

    monkeypatch.setattr(sys, "path", list(sys.path))  # remote puts demo/macapps (with its tools.py) on the path
    monkeypatch.setattr(remote, "HOME", tmp_path)
    session = remote.session_spec("pm-receipt-total-2")
    task = remote.session_task(session, 0)
    assert task["checker"] == "planner_mac" and task["expect"] == "amount"
    with pytest.raises(RuntimeError, match="only inside the benchmark VM"):
        remote.pm_prepare(task)
    manifest = pm.seed(tmp_path, task["id"], remote.pm_manifest_path())
    assert remote.pm_verify_clean(task) == (True, "clean")
    assert remote.pm_verify_clean({**task, "id": "pm-receipt-total-1"})[0] is False
    ok, message, _ = remote.check(task, pm.money(manifest["expected"]["total"]))
    assert ok and message == "passed"
    assert not remote.check(task, "$1.00")[0]
    remote.pm_cleanup()
    assert not remote.pm_manifest_path().exists() and not (tmp_path / pm.ROOT).exists()


def test_families_register_as_mac_finder_families_outside_every_held_out_benchmark():
    from tools.task_families import build_families, load_specs

    specs, sources = load_specs()
    assert "demo/macapps/planner_mac.json" in sources
    fams = [f for f in build_families(specs) if any(m.task_id.startswith("pm-") for m in f.members)]
    assert sorted(f.family_id for f in fams) == sorted(f"mac:finder:{fam}" for fam in pm.FAMILIES)
    assert all(not f.held_out and all(m.task_id.startswith("pm-") for m in f.members) for f in fams)
    split = json.loads((Path(__file__).resolve().parent.parent / "configs/planner-splits.json").read_text())
    assert all(f.family_id in split["families"] for f in fams)


def test_a_planner_session_trace_is_the_runs_transcript_for_the_inventory_and_the_freeze(tmp_path):
    from tools.planner_data_freeze import transcript_features
    from tools.trajectory_inventory import agent_log_for

    logs = tmp_path / "logs"
    logs.mkdir()
    trace = logs / "planner-compact-haiku__session__pm-receipt-ask-1__0__X.planner.jsonl"
    events = [{"type": "mcp_ready", "tools": {"snapshot": {}, "act": {}, "done": {}}},
              {"type": "call", "turn": 0, "name": "snapshot", "args": {}, "ok": True},
              {"type": "call", "turn": 1, "name": "act", "args": {"action": {"op": "click"}}, "ok": False},
              {"type": "turn_end", "index": 0, "outcome": "asked"},
              {"type": "call", "turn": 2, "name": "done", "args": {"result": {"answered": "receipt-1430.pdf"}}, "ok": True}]
    trace.write_text("".join(json.dumps(e) + "\n" for e in events))
    row = {"run_id": "planner-compact-haiku__session__pm-receipt-ask-1__0", "agent_kind": "planner",
           "launch_id": "planner-compact-haiku__session__pm-receipt-ask-1__0__X"}
    assert agent_log_for(tmp_path, row) == trace
    assert agent_log_for(tmp_path, {**row, "agent_kind": "claude"}) is None
    f = transcript_features(str(trace))
    assert f["surface"] == "current" and f["calls"] == 3 and f["errors"] == 1
    assert "ask" in f["done_kinds"] and "answered" in f["done_kinds"]


def test_session_budget_counts_the_document_reader_for_compact_planners_only():
    from demo.macapps import bench
    parse_agent = bench.resolve_agent
    assert bench.session_turn_calls(parse_agent("planner:scripted-evidence-compact")) == bench.SCRIPTED_TURN_CALLS
    assert bench.session_turn_calls(parse_agent("planner:compact-e2b")) == bench.SCRIPTED_TURN_CALLS
    assert bench.session_turn_calls(parse_agent("planner:qwen3-8b")) == bench.SESSION_TURN_CALLS  # plain arm: no reader
