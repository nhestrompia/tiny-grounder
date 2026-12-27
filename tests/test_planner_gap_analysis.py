"""Tests for the planner gap analysis tools, on small synthetic run directories."""
from __future__ import annotations

import json
from pathlib import Path

from tools import planner_gap_analysis as pga
from tools import planner_gap_labels as pgl


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _call(name: str, args: dict, result: object = None, is_error: bool = False) -> dict:
    return {"type": "call", "name": name, "args": args, "is_error": is_error,
            "result": result if isinstance(result, str) else json.dumps(result or {"ok": True})}


def _native_dir(tmp: Path) -> Path:
    d = tmp / "native"
    rows = [
        {"task_id": "notes-append-line", "launch_id": "L1", "success": True, "valid": True},
        {"task_id": "wpf-count-csv-1", "launch_id": "L2", "success": True, "valid": True},
        {"task_id": "wpf-count-csv-2", "launch_id": "L3", "success": False, "valid": True},
    ]
    _write_jsonl(d / "results.jsonl", rows)
    hint = {"ok": True, "data": {"status": "ok"}, "next_call": {"tool": "act", "arguments": {
        "actions": [{"op": "key", "chord": "cmd+s"}]}}}
    _write_jsonl(d / "logs" / "L1.server.jsonl", [
        _call("snapshot", {}),
        _call("act", {"actions": [{"op": "click", "ref": "ax-notes:r1:n4"},
                                  {"op": "type", "ref": "ax-notes:r1:n4", "text": "x", "replace": False},
                                  {"op": "snapshot"}]}, hint),
        _call("act", {"actions": [{"op": "key", "chord": "CMD+S"}]}),
        _call("done", {"result": {"completed": True}}),
    ])
    _write_jsonl(d / "logs" / "L2.server.jsonl", [
        _call("find", {"query": "csv", "k": 20}),
        _call("act", {"action": {"op": "click", "ref": "u1:02"}},
              {"ok": True, "data": {"status": "failed", "steps": [{"status": "failed"}]},
               "error": {"code": "stale_revision", "detail": "x"}}),
        _call("screenshot", {}, "<image>"),
        _call("act", {"actions": [{"op": "click", "ref": "u1:03"}, {"wait": 1}]}),
        _call("done", {"result": {"answered": "4"}}),
    ])
    _write_jsonl(d / "logs" / "L3.server.jsonl", [_call("done", {"result": {"not_found": "none"}})])
    return d


def _web_dir(tmp: Path) -> Path:
    d = tmp / "web"
    msgs = [
        {"message": {"content": [{"type": "tool_use", "id": "t1", "name": "mcp__grounder__read_rows",
                                  "input": {"collection": "C1", "where": {"a": 1}}}]}},
        {"message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                  "content": [{"type": "text", "text": '{"ok": true}'}]}]}},
        {"message": {"content": [{"type": "tool_use", "id": "t2", "name": "mcp__grounder__done",
                                  "input": {"result": {"answered": "7"}}}]}},
        {"message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "content": "ok"}]}},
    ]
    _write_jsonl(d / "logs" / "a.agent.jsonl", msgs)
    _write_jsonl(d / "results.jsonl", [{"task_id": "fx-x-1", "success": True, "transcript": "logs/a.agent.jsonl",
                                        "final_answer": "7"}])
    return d


def _planner_dir(tmp: Path) -> Path:
    d = tmp / "planner"
    _write_jsonl(d / "results.jsonl", [
        {"task_id": "notes-append-line", "launch_id": "P1", "success": "False", "valid": "True"},
        {"task_id": "wpf-count-csv-1", "launch_id": "P2", "success": "False", "valid": "True"},
    ])
    step = {"type": "model_step", "content": json.dumps({"op": "act", "target": "e3", "action": "append", "text": "x"}),
            "state": "Server suggests: act target=e3 action=append"}
    _write_jsonl(d / "logs" / "P1.planner.jsonl", [
        step,
        {"type": "call", "name": "act", "args": repr({"action": {"op": "type", "ref": "r", "text": "x", "replace": True}}),
         "ok": True, "receipt": json.dumps({"ok": True, "data": {"changed": ["page content changed"],
                                                                 "state_changes": [{"label": "Body"}]}})},
        {"type": "rejected", "code": "already_typed", "message": "typed"},
    ])
    rows = [{"type": "model_step", "content": json.dumps({"op": "act", "target": "e1", "action": "click"})}]
    rows += [{"type": "call", "name": "act", "args": repr({"action": {"op": "click", "ref": "u1"}}), "ok": False,
              "receipt": "{}"}]
    rows += [{"type": "call", "name": "act", "args": repr({"action": {"op": "click", "ref": "u1"}}), "ok": True,
              "receipt": "{}"} for _ in range(5)]
    _write_jsonl(d / "logs" / "P2.planner.jsonl", rows)
    return d


def _teacher_dir(tmp: Path) -> Path:
    d = tmp / "teacher"
    _write_jsonl(d / "results.jsonl", [
        {"task_id": "notes-append-line", "success": False, "tool_calls": 12},
        {"task_id": "notes-append-line", "success": True, "tool_calls": 8},
    ])
    return d


def _manifest(tmp: Path) -> list[dict]:
    return [
        {"dir": str(_native_dir(tmp)), "kind": "native", "platform": "macos", "label": "haiku-mac"},
        {"dir": str(_web_dir(tmp)), "kind": "web", "label": "haiku-web"},
        {"dir": str(_planner_dir(tmp)), "kind": "planner", "platform": "macos", "label": "e2b-mac"},
        {"dir": str(_teacher_dir(tmp)), "kind": "teacher-compact", "platform": "macos", "label": "compact-haiku"},
    ]


def test_op_token_flags_and_chords():
    assert pga.op_token({"op": "key", "chord": "command+shift+g"}) == "key:CMD+SHIFT+G"
    assert pga.op_token({"op": "type", "text": "a"}) == "type[noref]"
    assert pga.op_token({"op": "type", "ref": "r", "replace": True, "submit": True}) == "type[replace,submit]"
    assert pga.op_token({"op": "type", "ref": "r", "replace": False}) == "type[insert]"
    assert pga.op_token({"op": "menu", "path": ["File", "Save"]}) == "menu:path"
    assert pga.op_token({"wait": 2}) == "wait"


def test_failed_is_structural():
    ok_note = pga.Call("act", {}, False, json.dumps({"ok": True, "data": {"readback": {"note": "value_unavailable"}}}))
    assert not ok_note.failed() and ok_note.error_code() == ""
    step_fail = pga.Call("act", {}, False, json.dumps({"ok": True, "data": {"steps": [{"status": "failed"}]}}))
    assert step_fail.failed()
    coded = pga.Call("act", {}, False, json.dumps({"error": {"code": "stale_revision", "detail": "x"}}))
    assert coded.error_code() == "stale_revision"
    assert pga.Call("find", {}, True, "boom").failed()


def test_next_call_extraction_and_following():
    text = 'prefix {"ok": true, "next_call": {"tool": "find", "arguments": {"query": "a}b"}}, "x": 1}'
    hint = pga.extract_next_call(text)
    assert hint == {"tool": "find", "arguments": {"query": "a}b"}}
    tool, args = pga.hint_call(hint)
    assert pga.follows(pga.Call("find", {"query": "a}b"}, False, ""), tool, args)
    assert not pga.follows(pga.Call("find", {"query": "other"}, False, ""), tool, args)
    bare = pga.hint_call({"actions": [{"op": "click", "ref": "r1"}]})
    assert bare[0] == "act"
    assert pga.follows(pga.Call("act", {"actions": [{"op": "click", "ref": "r1"}, {"op": "snapshot"}]}, False, ""), *bare)
    assert pga.extract_next_call("no hint here") is None


def test_loaders_and_native_stats(tmp_path):
    runs = pga.load_manifest(_manifest(tmp_path))
    native = [r for r in runs if r.label == "haiku-mac"]
    assert [len(r.calls) for r in native] == [4, 5, 1]
    web = [r for r in runs if r.label == "haiku-web"][0]
    assert [c.name for c in web.calls] == ["read_rows", "done"] and web.platform == "web"
    planner = [r for r in runs if r.label == "e2b-mac"]
    assert planner[0].calls[0].args["action"]["replace"] is True and not planner[0].success
    teacher = [r for r in runs if r.arm == "teacher-compact"]
    assert len(teacher) == 2 and not teacher[0].calls

    use = pga.usage_stats(native)
    assert use["act_calls"] == 4 and use["batched_act_calls"] == 2 and use["max_batch"] == 3
    assert use["op_counts"]["wait"] == 1 and use["errors_by_code"] == {"stale_revision": 1}
    nc = pga.next_call_usage(native)
    assert nc["offered"] == 1 and nc["followed"] == 1
    shots = pga.screenshot_usage(native)
    assert shots["runs_with_screenshot"] == 1 and shots["followed_by_act"] == 1
    rec = pga.recovery_stats(native)
    assert rec["runs_with_error"] == 1 and rec["succeeded_anyway"] == 1


def test_procedures_cluster_by_signature(tmp_path):
    runs = [r for r in pga.load_manifest(_manifest(tmp_path)) if r.label == "haiku-mac"]
    first = runs[0]
    assert pga.skeleton(first)[0] == "observe"
    assert pga.procedure_signature(first) == ("click", "type[insert]", "key:CMD+S", "done:completed")
    second = runs[1]
    assert pga.procedure_signature(second) == ("click", "wait", "done:answered")  # the failed click is dropped
    procs = pga.cluster_procedures(runs)
    assert sum(p["runs"] for p in procs) == 2 and len(procs) == 2
    cov = pga.coverage_at(procs, (1, 25), 2)
    assert cov[1]["runs"] == 1 and cov[25]["runs"] == 2 and cov[25]["share"] == 1.0
    subs = pga.subprocedure_counts(runs)
    assert subs["save (CMD|CTRL+S)"]["runs"] == 1


def test_classify_label_wins_then_rules(tmp_path):
    runs = [r for r in pga.load_manifest(_manifest(tmp_path)) if r.label == "e2b-mac"]
    append, loop = runs
    assert pga.classify(append, {})["cause"] == "b"
    assert pga.classify(loop, {})["cause"] == "c"
    label = {"e2b-mac/wpf-count-csv-1": {"cause": "a", "why": "w", "fix": "procedures"}}
    assert pga.classify(loop, label) == {"cause": "a", "why": "w", "fix": "procedures", "source": "label"}
    assert any("rejected already_typed" in line for line in pga.excerpt(append))
    assert pga.compact_hint_use([append]) == {"receipts_with_next_call": 0, "states_showing_it": 1,
                                              "decisions_following_it": 1}
    assert pga.compact_effect_loss([append]) == {"acts_with_only_page_content_changed": 1,
                                                 "of_which_receipt_had_labelled_state_changes": 1}


def test_hidden_capabilities_and_context(tmp_path):
    runs = [r for r in pga.load_manifest(_manifest(tmp_path)) if r.label == "haiku-mac"]
    hidden = pga.hidden_capabilities(runs)
    assert hidden["batched act (2+ steps)"]["runs"] == 2
    assert hidden["batch ends in a read (snapshot/find/screenshot/ocr/read_text)"]["calls"] == 1
    assert hidden["type with replace=false/omitted on a ref (insert at caret)"]["successful_runs"] == 1
    assert hidden["wait step"]["calls"] == 1 and hidden["find with k/subgoal"]["calls"] == 1
    tag = next(k for k in hidden if k.startswith("done tagged"))
    assert hidden[tag] == {"calls": 1, "runs": 1, "successful_runs": 0}
    ctx = pga.native_context(runs, tool_schema_chars=4000, prompt_chars=0)
    assert ctx["runs"] == 3 and ctx["full_history_tokens"]["max"] >= 1000
    assert ctx["last3_receipts_tokens"]["max"] <= ctx["full_history_tokens"]["max"]
    assert ctx["calls"] == {"median": 4, "p90": 4, "max": 5}


def test_teacher_arm_comparison_matches_families(tmp_path):
    runs = pga.load_manifest(_manifest(tmp_path))
    native = [r for r in runs if r.label == "haiku-mac"]
    teacher = [r for r in runs if r.arm == "teacher-compact"]
    cmp = pga.teacher_arm_comparison(native, teacher)["macos"]
    assert cmp["families"] == 1
    assert cmp["compact"] == {"runs": 2, "passed": 1, "calls_per_run": 10.0}
    assert cmp["native"] == {"runs": 1, "passed": 1, "calls_per_run": 4.0}
    assert cmp["worse"] == [{"family": "notes-append-line", "compact": "1/2", "native": "1/1"}]


def test_summary_tables_and_main(tmp_path):
    manifest = _manifest(tmp_path)
    (tmp_path / "m.json").write_text(json.dumps(manifest))
    (tmp_path / "labels.json").write_text("{}")
    out = tmp_path / "out"
    assert pga.main(["--manifest", str(tmp_path / "m.json"), "--labels", str(tmp_path / "labels.json"),
                     "--out", str(out)]) == 0
    summary = json.loads((out / "summary.json").read_text())
    assert set(summary["native"]) == {"haiku-mac", "haiku-web"}  # teacher runs stay out of the native tables
    assert summary["planner"]["e2b-mac"]["causes"] == {"b": 1, "c": 1}
    assert summary["cause_vs_teacher"] == {"b": {"compact-Haiku passed": 1}, "c": {"no compact-Haiku run": 1}}
    tables = (out / "tables.md").read_text()
    assert "## Same model (Haiku), two arms" in tables and "| macos | 1 | 1/2 |" in tables
    assert "## Procedure coverage" in tables


def test_labels_fix_and_build(tmp_path):
    assert pgl.fix_for("a", "anything", True) == "procedures"
    assert pgl.fix_for("a", "anything", False) == "procedures (no teacher pass)"
    assert pgl.fix_for("b", "compact type sends replace=true, which overwrote", True) == "type-semantics"
    assert pgl.fix_for("f", "unmatched", True) == "other"
    assert pgl.family("wpf-count-csv-3") == "wpf-count-csv"
    labels = pgl.build(_manifest(tmp_path))
    assert set(labels) == {"e2b-mac/notes-append-line", "e2b-mac/wpf-count-csv-1"}
    # notes-append-line passed natively, and the teacher-compact pass must not count as a native one
    assert labels["e2b-mac/notes-append-line"]["fix"] == "type-semantics"
    assert labels["e2b-mac/wpf-count-csv-1"] == {
        "cause": "b", "why": pgl.FAMILY["wpf-count-csv"][1], "fix": "find-cap"}


def test_committed_labels_are_well_formed():
    labels = json.loads((Path(pga.__file__).with_name("planner_gap_labels.json")).read_text())
    assert len(labels) == 162
    assert all(v["cause"] in pga.CAUSES and v["why"] and v["fix"] for v in labels.values())
