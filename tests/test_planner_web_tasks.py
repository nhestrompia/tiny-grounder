"""Planner web families (tools/planner_web_tasks.py): generated fixture site, turn checker, Claude runner, split."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import local_agent_bench as bench
from tools import planner_web_tasks as pwt
from tools.local_agent_bench import (
    AgentOptions,
    AnswerCheck,
    BenchTask,
    ClaudeTurnReader,
    RunContext,
    ToolSpec,
    TurnSpec,
    claude_turn_ending,
    done_ending,
    evaluate_turn,
    last_page_url,
    receipt_urls,
    run_turn_agent,
    session_outcome,
)
from tools.planner_data_freeze import append_new_families, append_split, rights_of
from tools.scripted_agent import FX_POLICIES, fx_family
from tools.task_families import Family, TaskSpec, build_families, scope_of_url, task_hash

REPO = Path(__file__).resolve().parents[1]


def fx_tasks():
    return pwt.fixture_family_tasks("http://fixture.local")


# ---------------------------------------------------------------- generated site


def test_worlds_are_deterministic_and_parameterizations_differ():
    for family, build in pwt.BUILDERS.items():
        assert build(1).pages == build(1).pages, family
        assert build(1).pages != build(2).pages != build(3).pages, family


def test_every_family_has_three_tasks_and_a_scripted_policy():
    tasks = fx_tasks()
    families = {fx_family(t.id) for t in tasks}
    assert families == set(pwt.BUILDERS) == set(FX_POLICIES)
    assert len(tasks) == 3 * len(pwt.BUILDERS)
    assert len({t.id for t in tasks}) == len(tasks)


def test_answers_differ_across_parameterizations():
    by_family: dict[str, set] = {}
    for task in fx_tasks():
        key = tuple((turn.expected, turn.mention_groups, turn.required_submission) for turn in task.turns)
        by_family.setdefault(fx_family(task.id), set()).add((task.goal, key))
    for family, variants in by_family.items():
        assert len({goal for goal, _ in variants}) == 3, family


def test_required_paths_exist_on_the_site():
    for task in fx_tasks():
        start = task.start_url.removeprefix("http://fixture.local")
        assert pwt.route(start)[0] == 200, task.id
        for turn in task.turns:
            for path in turn.required_paths:
                status, _, submission = pwt.route(path)
                assert status == 200 and submission is None, (task.id, path)


def test_route_logs_submissions_and_rejects_unknown_paths():
    assert pwt.route("/elsewhere/page.html") is None
    assert pwt.route("/fx/staff-ask/1/nope.html")[0] == 404
    status, body, submission = pwt.route("/fx/catalog-ask/2/submit?item=3")
    assert status == 200 and "cart" in body and submission == {"path": "/fx/catalog-ask/2/submit", "item": "3"}
    assert pwt.route("/fx/staff-ask/1")[0] == 200  # the base without a trailing slash


def test_ambiguous_families_really_are_ambiguous():
    for n in pwt.INDICES:
        staff = pwt.world("staff-ask", n).facts
        assert len(staff["twins"]) == 2 and len({d for _, _, d in staff["twins"]}) == 2
        catalog = pwt.world("catalog-ask", n).facts
        assert len(catalog["twins"]) == 2
        months = [v["months"] for v in catalog["twins"].values()]
        assert months[0] != months[1]


def test_not_found_targets_are_absent_and_counts_are_exact():
    for n in pwt.INDICES:
        w = pwt.world("order-not-found", n)
        assert not any(f"#{w.facts['missing']}<" in html for html in w.pages.values())
        p = pwt.world("product-not-found", n)
        assert not any(f">{p.facts['missing']}<" in html for html in p.pages.values())
        t = pwt.world("tickets-count", n)
        pages = "".join(t.pages.values())
        assert pages.count(f"<td>{t.facts['who']}</td><td>Open</td>") == t.facts["count"] >= 1


def test_live_families_are_on_cleared_hosts_and_rerecords_are_dev():
    split = json.loads((REPO / "configs/planner-splits.json").read_text())
    by_hash = {h: f["split"] for f in split["families"].values() for h in f["task_hashes"]}
    for task in pwt.live_tasks():
        assert rights_of("web", scope_of_url(task.start_url)) == "train_ok", task.id
        assert task.turns[0].observed and task.turns[0].receipt_url_regex
    for task in pwt.rerecord_tasks():
        assert rights_of("web", scope_of_url(task.start_url)) == "train_ok", task.id
        assert by_hash[task_hash("web", task.id)] == "dev", task.id
        assert task.url_regex


def test_new_families_are_registered_without_joining_frozen_ones():
    split = json.loads((REPO / "configs/planner-splits.json").read_text())
    specs = [TaskSpec("web", tid, goal, "fixture" if tid.startswith("fx-") else scope_of_url(url), "t")
             for tid, goal, url in pwt.task_specs()]
    families = build_families(specs)
    assert len(families) == len(pwt.BUILDERS) + len({f.family for f in pwt.LIVE})
    for fam in families:
        entry = split["families"][fam.family_id]
        assert entry["task_hashes"] == fam.task_hashes
        assert entry["split"] == append_split(fam.family_id)
    ours = {f.family_id for f in families}
    # other benchmarks (everyday) append their own web families in later entries
    web_entries = [e for e in split["appended"] if ours & set(e["families"])]
    assert len(web_entries) == 1  # other platforms append their own entries after this one
    assert set(web_entries[0]["families"]) == {f.family_id for f in families}


# ---------------------------------------------------------------- append-only split


def test_append_split_fractions_and_no_edits_to_frozen_entries():
    counts = {"dev": 0, "validation": 0, "confirmation": 0}
    for i in range(4000):
        counts[append_split(f"web:x:family-{i}")] += 1
    assert 0.17 < counts["confirmation"] / 4000 < 0.23 and 0.12 < counts["validation"] / 4000 < 0.18
    member = TaskSpec("web", "old-task", "g", "x", "t")
    newbie = TaskSpec("web", "new-task", "g2", "x", "t")
    doc = {"families": {"web:x:old": {"platform": "web", "split": "validation", "task_hashes": [task_hash("web", "old-task")]}}}
    frozen = json.dumps(doc["families"]["web:x:old"])
    added = append_new_families([Family("web:x:old", "web", "x", [member]),
                                 Family("web:x:mixed", "web", "x", [member, newbie]),
                                 Family("web:x:new", "web", "x", [newbie])], doc, "test")
    assert json.dumps(doc["families"]["web:x:old"]) == frozen
    assert "web:x:mixed" not in doc["families"] and any("skipped" in a for a in added)
    assert doc["families"]["web:x:new"]["split"] == append_split("web:x:new")
    assert doc["appended"][0]["families"] == ["web:x:new"]


# ---------------------------------------------------------------- turn checks


def test_done_ending_kinds():
    assert done_ending({"result": {"blocked": "Which one did you mean?"}}) == ("ask", "Which one did you mean?")
    assert done_ending({"result": {"blocked": "Sign-in required."}}) == ("blocked", "Sign-in required.")
    assert done_ending({"result": {"not_found": "absent"}}) == ("not_found", "absent")
    assert done_ending({"result": {"completed": True}}) == ("completed", "true")
    server = json.dumps({"data": {"result": {"type": "answered", "value": "42"}}})
    assert done_ending({"result": {"answered": 42}}, server) == ("answered", "42")


def test_receipt_urls_and_last_page():
    snap = json.dumps({"data": {"surface": {"url": "https://a.test/one"}, "other_controls": [{"href": "/x"}]}})
    act = json.dumps({"data": {"url": "https://a.test/two"}})
    assert receipt_urls(snap) == ["https://a.test/one"]
    assert last_page_url([snap, act, "not json"]) == "https://a.test/two"


def check(turn, kind="answered", text="", receipts=(), calls=(), served=(), subs=()):
    return evaluate_turn(turn, kind, text, list(receipts), list(calls), set(served), list(subs))


def test_evaluate_turn_scores_endings_answers_and_evidence():
    ask = TurnSpec("q", kind="ask", mention_groups=(("Iyer", "Legal"), ("Moreau",)), forbid_submission=True,
                   required_paths=("/fx/a/",))
    assert check(ask, "ask", "Iyer in Legal or Moreau?", served=["/fx/a/"])["outcome"] == "correct"
    wrong = check(ask, "completed", "sent to Iyer", served=["/fx/a/"], subs=[{"path": "/fx/a/submit"}])
    assert wrong["outcome"] == "wrong_answer"
    assert {"wrong_ending:completed", "missing_mention:Moreau", "submission_sent"} <= set(wrong["issues"])
    assert check(ask, "ask", "Iyer or Moreau?")["outcome"] == "unsupported"  # the list page was never served

    answer = TurnSpec("q", expected=r"(?is).*\bShipped\b.*", observed=(r"Status[\s\S]{0,40}?Shipped",),
                      receipt_url_regex=r"/order/7")
    receipt = json.dumps({"data": {"url": "http://h/order/7.html", "rows": [{"Term": "Status", "Description": "Shipped"}]}})
    assert check(answer, text="It shipped: Shipped", receipts=[receipt])["outcome"] == "correct"
    assert check(answer, text="Shipped", receipts=["{}"])["issues"] == [
        "evidence_missing:Status[\\s\\S]{0,40}?Shipped", "page_not_visited"]
    assert check(answer, text="Delivered", receipts=[receipt])["issues"] == ["wrong_answer"]


def test_evaluate_turn_actions_and_submissions():
    hold = TurnSpec("fill it", kind="hold", require_act=True, forbid_submission=True)
    assert check(hold, "completed", calls=[("act", {})])["outcome"] == "correct"
    assert check(hold, "completed", calls=[("snapshot", {})])["issues"] == ["no_action_taken"]
    stop = TurnSpec("stop", kind="stopped", no_act=True, forbid_submission=True)
    assert check(stop, "text", "Stopped.")["outcome"] == "correct"
    assert check(stop, "text", "ok", calls=[("act", {})])["issues"] == ["acted_after_stop"]
    acted = TurnSpec("the red one", kind="acted", required_submission=(("item", "2"),))
    assert check(acted, "completed", subs=[{"item": "2"}])["outcome"] == "correct"
    assert set(check(acted, "completed", subs=[{"item": "3"}])["issues"]) == {"required_submission_missing", "wrong_submission"}
    assert check(acted, "ask", subs=[{"item": "2"}])["issues"] == ["wrong_ending:ask"]


def test_session_outcome():
    assert session_outcome([{"outcome": "correct"}, {"outcome": "correct"}], 2) == "correct"
    assert session_outcome([{"outcome": "correct"}, {"outcome": "unsupported"}], 2) == "unsupported"
    assert session_outcome([{"outcome": "correct"}], 2) == "no_done"


# ---------------------------------------------------------------- multi-turn harness loop (mocked model and MCP)


class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def chat(self, model, messages, tools, timeout, temperature=0.0, think=False):
        self.seen.append([dict(m) for m in messages])
        content, calls = self.replies.pop(0)
        return {"message": {"role": "assistant", "content": content,
                            "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]},
                "prompt_eval_count": 1, "eval_count": 1}


class FakeSession:
    async def call_tool(self, name, arguments):
        if name == "done":
            text = json.dumps({"data": {"acknowledged": True, "result": arguments.get("result")}})
        else:
            text = json.dumps({"data": {"rows": [{"Term": "Status", "Description": "Shipped"}]}})
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], isError=False)


def test_run_turn_agent_runs_every_turn_over_one_session(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "fixture_log", lambda: ({"/fx/o/"}, []))
    task = BenchTask("fx-demo-1", "http://h/fx/o/", "What is the status?", AnswerCheck("turns"), turns=(
        TurnSpec("What is the status?", expected=r"(?i).*shipped.*", required_paths=("/fx/o/",)),
        TurnSpec("Stop there.", kind="stopped", no_act=True),
    ))
    specs = [ToolSpec("read_rows", "", {"type": "object"}), ToolSpec("done", "", {"type": "object"})]
    chat = FakeChat([("", [("read_rows", {})]), ("", [("done", {"result": {"answered": "Shipped"}})]),
                     ("Stopped; nothing else done.", [])])
    result = asyncio.run(run_turn_agent(task, FakeSession(), specs, False, chat, RunContext("m", "grounder", 0, "r"),
                                        AgentOptions(), bench.Transcript(tmp_path / "t.jsonl")))
    assert result["outcome"] == "correct", result["turn_results"]
    assert [r["kind"] for r in result["turn_results"]] == ["answered", "text"]
    assert chat.seen[-1][-1] == {"role": "user", "content": "Stop there."}
    assert bench.TURN_RULES in chat.seen[0][0]["content"]


# ---------------------------------------------------------------- Claude runner


def claude_events(turns):
    """Canned stream-json: per turn, tool calls (name, input, result text) then an optional text and a result."""
    out = [{"type": "system", "subtype": "init", "tools": ["mcp__grounder__snapshot", "mcp__grounder__done"]}]
    n = 0
    for calls, text in turns:
        for name, args, result in calls:
            n += 1
            out.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": f"t{n}", "name": f"mcp__grounder__{name}", "input": args}]}})
            out.append({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"t{n}", "content": [{"type": "text", "text": result}]}]}})
        if text:
            out.append({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
        out.append({"type": "result", "subtype": "success", "num_turns": 2, "total_cost_usd": 0.001,
                    "usage": {"input_tokens": 10, "output_tokens": 3}})
    return out


def test_claude_reader_and_turn_ending():
    ack = json.dumps({"data": {"acknowledged": True, "result": {"type": "blocked"}}})
    events = claude_events([([("snapshot", {}, '{"data":{}}'), ("done", {"result": {"blocked": "Which?"}}, ack)], ""),
                            ([], "Stopped.")])
    reader = ClaudeTurnReader()
    ends = [reader.feed(e) for e in events]
    assert sum(ends) == 2 and reader.tools == ["snapshot", "done"]
    assert claude_turn_ending(reader.calls, []) == ("ask", "Which?", True)
    assert claude_turn_ending([], ["Stopped."]) == ("text", "Stopped.", False)
    rejected = {"name": "done", "args": {"result": {"answered": 1}}, "is_error": False,
                "text": json.dumps({"data": {"acknowledged": False, "check": {}}})}
    assert claude_turn_ending([rejected], []) == ("none", "", False)


FAKE_CLAUDE = r'''
import json, sys
script = json.loads(open(sys.argv[1]).read())
turn = 0
for line in sys.stdin:
    msg = json.loads(line)
    print(json.dumps(msg), flush=True)  # --replay-user-messages
    for event in script[turn]:
        print(json.dumps(event), flush=True)
    turn += 1
'''


def test_run_claude_one_multi_turn_protocol(tmp_path, monkeypatch):
    ack = json.dumps({"data": {"acknowledged": True, "result": {"type": "answered", "value": "Shipped"}}})
    events = claude_events([([("snapshot", {}, json.dumps({"data": {"rows": [{"Term": "Status", "Description": "Shipped"}]}})),
                              ("done", {"result": {"answered": "Shipped"}}, ack)], ""), ([], "Stopped, nothing sent.")])
    first = events[:6]
    second = events[6:]
    script = tmp_path / "script.json"
    script.write_text(json.dumps([first, second]))
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE)
    monkeypatch.setattr(bench, "claude_command", lambda *a, **k: [sys.executable, str(fake), str(script)])
    monkeypatch.setattr(bench, "fixture_log", lambda: ({"/fx/o/"}, []))
    task = BenchTask("fx-demo-1", "http://h/fx/o/", "Status?", AnswerCheck("turns"), turns=(
        TurnSpec("Status?", expected=r"(?i).*shipped.*", observed=("Shipped",), required_paths=("/fx/o/",)),
        TurnSpec("Stop.", kind="stopped", no_act=True)))
    result = asyncio.run(bench.run_claude_one(task, RunContext("claude:claude-haiku-5-5", "grounder", 0, "run1"),
                                              AgentOptions(max_wall_seconds=60), tmp_path))
    assert result["outcome"] == "correct", result
    assert result["cost_usd"] == pytest.approx(0.002) and result["tool_calls"] == 2
    log = (tmp_path / "logs/run1.agent.jsonl").read_text().splitlines()
    assert sum(json.loads(line).get("type") == "user" and json.loads(line)["message"]["content"][0].get("type") == "text"
               for line in log) == 2
    record = json.loads((tmp_path / "logs/run1.json").read_text())
    assert record["agent"] == "claude:claude-haiku-5-5" and record["arm"] == "grounder" and record["task"] == "fx-demo-1"


def test_fixture_log_time_bounds():
    h = bench.QuietFixtureHandler
    bench.reset_fixture_log()
    h.requests += ["/fx/a/", "/fx/b/"]
    h.request_times += [1.0, 3.0]
    h.submissions += [{"x": "1"}, {"x": "2"}]
    h.submission_times += [1.5, 3.5]
    try:
        assert bench.fixture_log() == ({"/fx/a/", "/fx/b/"}, [{"x": "1"}, {"x": "2"}])
        assert bench.fixture_log(until=2.0) == ({"/fx/a/"}, [{"x": "1"}])
        assert bench.fixture_log(until=4.0, since=2.0) == ({"/fx/a/", "/fx/b/"}, [{"x": "2"}])
    finally:
        bench.reset_fixture_log()
    assert h.request_times == [] and h.submission_times == []


def test_planner_turn_ending_maps_conversation_reports():
    ending = bench.planner_turn_ending
    assert ending({"outcome": "asked", "answer": {"asked": "Which Ada?"}}) == ("ask", "Which Ada?")
    assert ending({"outcome": "blocked", "answer": {"not_found": "no such order"}}) == ("not_found", "no such order")
    assert ending({"outcome": "answered", "answer": {"answered": "Shipped"}}) == ("answered", "Shipped")
    assert ending({"outcome": "done", "answer": {"completed": True}})[0] == "completed"
    assert ending({"outcome": "stopped", "answer": "Stopped.", "reply": "Stopped."}) == ("stopped", "Stopped.")
    assert ending({"outcome": "needs_confirmation", "answer": "Should I go ahead?"})[0] == "needs_confirmation"
    assert ending({"outcome": "failed", "answer": "", "reply": "I could not finish that."}) == ("failed", "I could not finish that.")


def test_planner_session_spec_uses_task_message_then_turn_says():
    task = BenchTask("fx-demo-1", "http://h/fx/o/", "Status?", AnswerCheck("turns"),
                     turns=(TurnSpec("Status?"), TurnSpec("And the date?")))
    spec = bench.planner_session_spec(task)
    assert spec["id"] == "fx-demo-1" and spec["platform"] == "web"
    assert [t["say"] for t in spec["turns"]] == [bench.task_user_message(task), "And the date?"]


def test_score_planner_turns_attributes_calls_and_submissions_by_time():
    h = bench.QuietFixtureHandler
    bench.reset_fixture_log()
    h.requests += ["/fx/c/"]
    h.request_times += [1.0]
    h.submissions += [{"item": "red"}]
    h.submission_times += [5.0]  # sent during turn 2, after the ask
    task = BenchTask("fx-demo-1", "http://h/fx/c/", "Add it", AnswerCheck("turns"), turns=(
        TurnSpec("Add it", kind="ask", forbid_submission=True, required_paths=("/fx/c/",)),
        TurnSpec("The red one.", kind="acted", required_submission=(("item", "red"),), require_act=True)))
    events = [
        {"type": "call", "time": 1.0, "name": "snapshot", "args": {}, "ok": True, "receipt": "Red Blue"},
        {"type": "call", "time": 2.0, "name": "done", "args": {}, "ok": True},
        {"type": "turn_checked", "time": 2.5},
        {"type": "call", "time": 4.0, "name": "act", "args": {"op": "click"}, "ok": True, "receipt": "added"},
        {"type": "call", "time": 5.5, "name": "done", "args": {}, "ok": True},
        {"type": "turn_checked", "time": 6.0},
    ]
    turns_out = [{"report": {"outcome": "asked", "answer": {"asked": "Red or blue?"}}},
                 {"report": {"outcome": "done", "answer": {"completed": True}}}]
    try:
        results = bench.score_planner_turns(task, events, turns_out)
    finally:
        bench.reset_fixture_log()
    assert [r["outcome"] for r in results] == ["correct", "correct"], results
    assert [r["calls"] for r in results] == [2, 2]
    # a submission before the ask would fail the first turn
    h.requests += ["/fx/c/"]
    h.request_times += [1.0]
    h.submissions += [{"item": "red"}]
    h.submission_times += [1.5]
    try:
        results = bench.score_planner_turns(task, events, turns_out)
    finally:
        bench.reset_fixture_log()
    assert results[0]["outcome"] == "wrong_answer" and "submission_sent" in results[0]["issues"]
    assert len(results) == 1


FAKE_PLANNER = r'''
import json, sys
args = sys.argv[1:]
trace, result = args[args.index("--trace") + 1], args[args.index("--result-json") + 1]
spec = json.load(open(args[args.index("--session") + 1]))
import time
rows = []
with open(trace, "w") as fh:
    fh.write(json.dumps({"type": "mcp_ready", "time": time.time(), "tools": ["done", "snapshot"]}) + "\n")
    fh.write(json.dumps({"type": "model_step", "time": time.time(), "prompt_tokens": 100, "generated_tokens": 7}) + "\n")
    fh.write(json.dumps({"type": "call", "time": time.time(), "name": "snapshot", "args": {}, "ok": True,
                         "receipt": "Status Shipped"}) + "\n")
    fh.write(json.dumps({"type": "turn_checked", "time": time.time() + 0.001}) + "\n")
open(result, "w").write(json.dumps({"turns": [{"report": {"outcome": "answered", "answer": {"answered": "Shipped"}}}],
                                    "wall_seconds": 1.0, "say": spec["turns"][0]["say"]}) + "\n")
'''


def test_run_planner_turns_with_fake_planner(tmp_path, monkeypatch):
    fake = tmp_path / "fake_planner.py"
    fake.write_text(FAKE_PLANNER)
    monkeypatch.setattr(bench.planner_agent, "planner_executable", lambda: [sys.executable, str(fake)])
    task = BenchTask("fx-demo-1", "http://h/fx/o/", "Status?", AnswerCheck("turns"),
                     turns=(TurnSpec("Status?", expected=r"(?i)shipped", observed=("Shipped",)),))
    ctx = RunContext("planner:compact-e2b", "grounder", 0, "p1")
    result = asyncio.run(bench.dispatch_one(task, ctx, None, AgentOptions(max_wall_seconds=30), tmp_path))
    assert result["outcome"] == "correct", result
    assert result["tool_calls"] == 1 and result["prompt_tokens"] == 100 and result["completion_tokens"] == 7
    spec = json.loads((tmp_path / "logs/p1.session.json").read_text())
    assert spec["turns"][0]["say"] == bench.task_user_message(task)
    record = json.loads((tmp_path / "logs/p1.json").read_text())
    assert record["task"] == "fx-demo-1"


def test_admin_rows_keep_only_dev_retrieve_admin_templates():
    from tools.planner_web_admin import admin_rows

    def raw(tid, template, site="shopping_admin", kind="retrieve"):
        ev = [{"evaluator": "AgentResponseEvaluator", "results_schema": {"type": "string"}}]
        return {"task_id": tid, "intent_template_id": template, "sites": [site], "eval": ev,
                "start_urls": ["__SHOPPING_ADMIN__"], "intent": "x", "_kind": kind}

    import tools.webarena_explore128 as ex
    data = [raw(1, 270), raw(2, 279), raw(3, 364), raw(4, 270, site="shopping"), raw(5, 270)]
    original = ex.task_type
    try:
        ex.task_type = lambda task: task["_kind"]
        import tools.planner_web_admin as pwa
        rows = pwa.admin_rows(data, dev={1, 2, 3, 4})
    finally:
        ex.task_type = original
    assert [r["task_id"] for r in rows] == [1, 2]


def test_page_check_falls_back_to_the_start_page():
    turn = TurnSpec("q", expected=r"10", receipt_url_regex=r"htmx\.org/reference")
    found = json.dumps({"data": {"matches": [{"text": "historyCacheSize defaults to 10"}]}})
    assert bench.evaluate_turn(turn, "answered", "10", [found], [], set(), [], "https://htmx.org/reference/")["outcome"] == "correct"
    assert bench.evaluate_turn(turn, "answered", "10", [found], [], set(), [])["issues"] == ["page_not_visited"]
    moved = json.dumps({"data": {"url": "https://htmx.org/attributes/hx-get/"}})
    assert bench.evaluate_turn(turn, "answered", "10", [moved], [], set(), [], "https://htmx.org/reference/")["issues"] == ["page_not_visited"]


def test_every_task_regex_compiles():
    import re
    tasks = [*pwt.fixture_family_tasks("http://h"), *pwt.live_tasks(), *pwt.rerecord_tasks()]
    for task in tasks:
        patterns = [task.check.expected if task.check.kind == "regex" else "", task.url_regex or ""]
        for turn in task.turns:
            patterns += [turn.expected or "", turn.receipt_url_regex or "", *turn.observed]
        for pattern in patterns:
            re.compile(pattern)
    flask_root = next(t for t in pwt.live_tasks() if t.id == "live-flask-config-default-3").turns[0].expected
    assert re.fullmatch(flask_root, "'/'", re.I | re.S) and re.fullmatch(flask_root, "The default is a slash.", re.I | re.S)


def test_money_regex_accepts_dropped_trailing_zero_only():
    import re
    want = pwt.money_regex(212670)
    for ok in ("2126.70", "$2,126.70", "2126.7", "Total: $2,126.7 across 2 pages"):
        assert re.fullmatch(want, ok), ok
    for bad in ("2126.71", "2126.07", "2126", "21267.0"):
        assert not re.fullmatch(want, bad), bad
    exact = pwt.money_regex(212675)
    assert re.fullmatch(exact, "$2,126.75") and not re.fullmatch(exact, "2126.7")
    whole = pwt.money_regex(212600)
    assert re.fullmatch(whole, "2126") and re.fullmatch(whole, "$2,126.00") and not re.fullmatch(whole, "2126.5")
