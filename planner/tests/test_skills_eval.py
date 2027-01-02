"""Offline skill-decision eval: gold extraction from synthetic traces, argument scoring, the resumable runner."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

from grounder_planner import skills_eval as se

SYSTEM = "You complete a computer task by choosing skills. (synthetic)"
SKILLS = ["click", "find_and_select", "read_value", "rename", "type_into", "ask_user", "report_blocked"]
STATE = ('Goal: rename alpha.txt to beta.txt\n\n--- State ---\nFront window: "scratch"\nOn screen (most relevant first):\n'
         '- image "alpha.txt" selected=false\n- button "Save changes"\n- textbox "Name:"\n\n--- Results so far ---\n(none yet)')


def ev(kind: str, **kw):
    return {"type": kind, "time": "0", **{k: (v if isinstance(v, str) else str(v)) for k, v in kw.items()}}


def step(turn: int, content: dict, follow: list[dict]) -> list[dict]:
    return [ev("model_step", turn=turn, wall_ms=900.0, content=json.dumps(content), state=f"{STATE}\nturn {turn}"),
            *follow]


def write_trace(folder: Path, task: str, success: bool, events: list[dict]) -> None:
    logs = folder / task / "logs"
    logs.mkdir(parents=True)
    (folder / task / "results.jsonl").write_text(json.dumps({"task_id": task, "success": success, "valid": True}) + "\n")
    rows = [ev("session_start", system_prompt=SYSTEM, skills=SKILLS, goal="g"), *events, ev("session_end")]
    (logs / f"planner-skills-haiku__tiny-grounder__{task}__0__x.planner.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n")


def splits_file(tmp: Path, tasks: dict[str, str]) -> Path:
    fams = {f"mac:app:{t}": {"platform": "mac", "split": s,
                             "task_hashes": [hashlib.sha256(f"mac:{t}".encode()).hexdigest()[:16]]}
            for t, s in tasks.items()}
    p = tmp / "splits.json"
    p.write_text(json.dumps({"families": fams}))
    return p


def test_build_keeps_only_verified_reads_and_accepted_finish(tmp_path):
    runs = tmp_path / "runs"
    events = [
        *step(1, {"skill": "rename", "args": {"item": "alpha.txt", "new_name": "b"}},
              [ev("skill", skill="rename", ok=False, verified=None)]),  # failed: dropped
        *step(2, {"skill": "find_and_select", "args": {"item": "alpha.txt", "search": None}},
              [ev("skill", skill="find_and_select", ok=True, verified=True)]),  # verified: kept
        *step(3, {"skill": "click", "args": {"target": "Save changes"}},
              [ev("skill", skill="click", ok=True, verified=None)]),  # ran, not verified: dropped
        *step(4, {"skill": "read_value", "args": {"query": "alpha"}},
              [ev("skill", skill="read_value", ok=True, verified=None)]),  # read ok: kept
        *step(5, {"skill": "read_value", "args": {"query": "alpha"}}, [ev("repeat", skill="read_value")]),  # refused
        *step(6, {"skill": "type_into", "args": {"target": "Name:", "text": "x"}},
              [ev("skill", skill="type_into", ok=True, verified=True)]),  # later redone on the same target: dropped
        *step(7, {"skill": "type_into", "args": {"target": "Name:", "text": "beta.txt"}},
              [ev("skill", skill="type_into", ok=True, verified=True)]),  # kept
        *step(8, {"skill": "finish", "args": {"status": "completed", "answer": None}},
              [ev("finish_refused", reason="x")]),  # refused finish: dropped
        *step(9, {"skill": "finish", "args": {"status": "completed", "answer": None}}, [ev("done", ok=True)]),
    ]
    write_trace(runs, "rename-dev", True, events)
    write_trace(runs, "rename-failed", False, events)  # a failing task gives no gold
    items, systems, stats = se.build([("h", "mac", runs)], se.Splits(splits_file(tmp_path, {"rename-dev": "dev",
                                                                                         "rename-failed": "dev"})))
    assert [(i.turn, i.gold_skill) for i in items] == [(2, "find_and_select"), (4, "read_value"), (7, "type_into"),
                                                         (9, "finish")]
    assert items[-1].gold_kind == "completed" and items[0].gold_kind == "act" and items[1].gold_kind == "read"
    assert all(i.split == "dev" and i.platform == "mac" for i in items)
    assert list(systems.values()) == [SYSTEM]
    assert stats["failed_task_traces"] == 1
    assert items[0].gold_args == {"item": "alpha.txt"}  # nulls dropped


def test_terminal_skill_kind_and_split_lookup(tmp_path):
    runs = tmp_path / "runs"
    write_trace(runs, "ask-val", True, [
        *step(1, {"skill": "ask_user", "args": {"question": "Which Amara?"}},
              [ev("skill", skill="ask_user", ok=True, verified=None), ev("done", ok=True)])])
    items, _, _ = se.build([("h", "mac", runs)], se.Splits(splits_file(tmp_path, {"ask-val": "validation"})))
    assert len(items) == 1 and items[0].gold_kind == "ask" and items[0].split == "validation"


def item(skill: str, args: dict, kind: str = "act") -> dict:
    return {"id": "x", "gold_skill": skill, "gold_args": args, "gold_kind": kind, "user": STATE}


def test_target_resolves_to_same_state_element():
    it = item("click", {"target": "Save changes"})
    assert se.score_one(it, '{"skill": "click", "args": {"target": "save  changes"}}')["full_ok"]
    assert se.score_one(it, '{"skill": "click", "args": {"target": "button \\"Save changes\\""}}')["full_ok"]
    assert se.score_one(it, '{"skill": "click", "args": {"target": "Save"}}')["full_ok"]  # unique part of one label
    s = se.score_one(it, '{"skill": "click", "args": {"target": "Cancel"}}')
    assert s["skill_ok"] and not s["args_ok"] and s["bad_keys"] == ["target"]
    t = item("type_into", {"target": "Name:", "text": "beta.txt"})
    assert se.score_one(t, '{"skill": "type_into", "args": {"target": "Name", "text": "beta.txt", "replace": true,'
                           ' "submit": null}}')["full_ok"]  # defaults spelled out are the same decision
    bad = se.score_one(t, '{"skill": "type_into", "args": {"target": "Name:", "text": "beta"}}')
    assert bad["bad_keys"] == ["text"]  # text needs an exact match


def test_finish_kind_and_answer():
    ans = item("finish", {"status": "answered", "answer": "6570"}, kind="answered")
    assert se.score_one(ans, '{"skill": "finish", "args": {"status": "answered", "answer": " 6570 "}}')["full_ok"]
    wrong = se.score_one(ans, '{"skill": "finish", "args": {"status": "answered", "answer": "6571"}}')
    assert wrong["kind_ok"] and not wrong["full_ok"]
    early = se.score_one(item("read_value", {"query": "port"}, kind="read"),
                         '{"skill": "finish", "args": {"status": "completed", "answer": null}}')
    assert not early["skill_ok"] and early["pred_kind"] == "completed"
    ask = item("ask_user", {"question": "Which Amara?"}, kind="ask")
    assert se.score_one(ask, '{"skill": "ask_user", "args": {"question": "Amara Iyer or Amara Moreau?"}}')["full_ok"]
    assert not se.score_one(ask, "not json")["parsed"]
    # the planner turns a completion carrying the read value into an answer, and cuts the value out of a sentence
    conv = se.score_one(ans, '{"skill": "finish", "args": {"status": "completed", "answer": "6570"}}')
    assert conv["full_ok"] and conv["pred_kind"] == "answered"
    assert se.score_one(ans, '{"skill": "finish", "args": {"status": "answered", "answer": "The port is 6570."}}')["full_ok"]
    # a read with other arguments is wrong under the strict rule, right under the lenient one
    rd = se.score_one(item("read_value", {"query": "port"}, kind="read"), '{"skill": "read_value", "args": {"query": "[server]"}}')
    assert not rd["full_ok"] and rd["full_lenient_ok"]


def test_summary_macro_and_latency():
    base = {"split": "dev", "run": "r", "task_id": "t"}
    items = [{**item("click", {"target": "Save changes"}), **base, "id": "a", "platform": "mac"},
             {**item("click", {"target": "Save changes"}), **base, "id": "b", "platform": "win"}]
    preds = {"a": {"wall_ms": 100.0, "score": se.score_one(items[0], '{"skill":"click","args":{"target":"Save changes"}}')},
             "b": {"wall_ms": 300.0, "score": se.score_one(items[1], '{"skill":"save","args":{}}')}}
    out = se.summarise(items, preds)
    assert out["dev"]["macro"]["full_ok"] == 0.5 and out["dev"]["platforms"]["win"]["skill_ok"] == 0.0
    assert out["latency"]["median_ms"] == 200.0
    assert out["dev"]["platforms"]["mac"]["trajectory_ok"] == 1.0 and out["dev"]["platforms"]["win"]["trajectory_ok"] == 0.0


def test_run_items_is_resumable_and_sends_the_grammar(tmp_path):
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"skill":"save","args":{}}'},
                                                      "finish_reason": "stop"}],
                                         "timings": {"prompt_n": 10, "prompt_ms": 5, "predicted_n": 8,
                                                     "predicted_ms": 40}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    its = [{"id": f"i{n}", "system_id": "s", "user": "u", "skills": ["save", "click"]} for n in range(3)]
    out = tmp_path / "pred.jsonl"
    out.write_text(json.dumps({"id": "i0", "content": "{}"}) + "\n")
    n = se.run_items(its, {"s": "sys"}, out, "http://x", thinking=False, thinking_budget=None, max_tokens=64,
                     limit_s=60, client=client)
    assert n == 2 and len(sent) == 2
    schema = sent[0]["response_format"]["json_schema"]["schema"]
    assert [b["properties"]["skill"]["const"] for b in schema["anyOf"]] == ["save", "click", "finish"]
    assert sent[0]["temperature"] == 0.0 and sent[0]["thinking_budget_tokens"] == 0
    rows = se.load_jsonl(out)
    assert rows[-1]["generated_tokens"] == 8 and rows[-1]["decode_ms"] == 40.0


def test_error_classes():
    rd = item("read_value", {"query": "port"}, kind="read")
    assert se.error_class(rd, se.score_one(rd, '{"skill":"finish","args":{"status":"completed","answer":null}}')) == "premature_finish"
    assert se.error_class(rd, se.score_one(rd, '{"skill":"read_rows","args":{}}')) == "wrong_skill"
    ck = item("click", {"target": "Save changes"})
    assert se.error_class(ck, se.score_one(ck, '{"skill":"click","args":{"target":"Cancel"}}')) == "wrong_target"
    ty = item("type_into", {"target": "Name:", "text": "beta.txt"})
    assert se.error_class(ty, se.score_one(ty, '{"skill":"type_into","args":{"target":"Name:","text":"b"}}')) == "wrong_text"
    fin = item("finish", {"status": "completed"}, kind="completed")
    assert se.error_class(fin, se.score_one(fin, '{"skill":"save","args":{}}')) == "missed_finish"


def test_gave_up_terminal_is_not_gold(tmp_path):
    runs = tmp_path / "runs"
    write_trace(runs, "gave-up", True, [
        *step(1, {"skill": "report_blocked", "args": {"reason": "The call budget of 50 was used up; task not finished."}},
              [ev("skill", skill="report_blocked", ok=True, verified=None), ev("done", ok=True)])])
    items, _, _ = se.build([("h", "mac", runs)], se.Splits(splits_file(tmp_path, {"gave-up": "dev"})))
    assert items == []


def test_task_rights_classifies_families_and_research_only():
    assert se.task_rights("mac", "mac:finder:rename") == "ours"
    assert se.task_rights("windows", "windows:calculator:add") == "ours"
    assert se.task_rights("web", "web:fixture:fx-booking-stop") == "ours"
    assert se.task_rights("web", "web:kubernetes.io:docs") == "train_ok"
    assert se.task_rights("web", "web:en.wikipedia.org:wiki") == "eval_only"
    assert se.task_rights("web", "web:webarena:shopping_admin:task") == "train_ok"
    assert se.task_rights("web", "web:webarena:shopping:task") == "eval_only"
    assert se.task_rights("web", "wa:gitlab:289") == "eval_only"
    assert se.task_rights("web", "wa:shopping_admin:123") == "train_ok"
    assert se.task_rights("web", "pub:mind2web:example.com") == "research_only"
    assert se.task_rights("windows", "pub:deskforge:notepad") == "train_ok"
    assert se.task_rights("web", "unknown") == "unclear"


def test_missing_rights_rules_fail_closed(monkeypatch):
    monkeypatch.setattr(se, "_rights_rules", lambda: None)
    for platform, family in (("mac", "mac:finder:rename"), ("windows", "windows:calculator:add"),
                             ("web", "web:fixture:fx-booking-stop")):
        assert se.task_rights(platform, family) == "unclear"


def test_task_rights_is_independent_of_cwd(tmp_path):
    code = (
        "from grounder_planner import skills_eval as se;"
        "print(se.task_rights('web', 'web:fixture:fx-booking-stop'));"
        "print(se.task_rights('web', 'web:en.wikipedia.org:wiki'));"
        "print(se.task_rights('web', 'wa:gitlab:289'));"
        "print(se.task_rights('mac', 'mac:finder:rename'));"
        "print(se.task_rights('web', 'pub:mind2web:example.com'))"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True,
                         check=True).stdout
    assert out.splitlines() == ["ours", "eval_only", "eval_only", "ours", "research_only"]


def test_build_excludes_research_only_tasks(tmp_path):
    runs = tmp_path / "runs"
    write_trace(runs, "mind2web-task", True, [
        *step(1, {"skill": "read_value", "args": {"query": "x"}},
              [ev("skill", skill="read_value", ok=True, verified=None)])])
    family = "pub:mind2web:example.com"
    digest = hashlib.sha256(b"web:mind2web-task").hexdigest()[:16]
    splits = tmp_path / "splits.json"
    splits.write_text(json.dumps({"families": {family: {"platform": "web", "split": "dev", "task_hashes": [digest]}}}))
    items, _, stats = se.build([("h", "web", runs)], se.Splits(splits))
    assert items == [] and stats["research_only_skipped"] == 1
