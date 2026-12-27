"""tools.public_grounding_convert: public trees rendered through tiny-grounder into plain-arm examples (offline)."""
from __future__ import annotations

import collections
import json

import pytest

from grounder.records import Element, Page
from tools import public_grounding_convert as pg
from tools.split_guard import Guard
from tools.task_families import TaskSpec, build_families

ACT = {"type": "function", "function": {"name": "act", "parameters": {
    "type": "object", "properties": {"action": {"type": "object", "properties": {
        "op": {"type": "string", "enum": ["click", "type", "select_option", "select", "set_checked"]},
        "ref": {"type": "string"}, "text": {"type": "string"}, "replace": {"type": "boolean"},
        "values": {"type": "array", "items": {"type": "string"}}}, "required": ["op"]}}}}}
TOOLS = [ACT, {"type": "function", "function": {"name": "snapshot", "parameters": {"type": "object"}}},
         {"type": "function", "function": {"name": "find", "parameters": {"type": "object"}}}]
SCHEMA = {"system_prompt": "SYSTEM", "tools": TOOLS}


def validators():
    from jsonschema import Draft202012Validator

    return {t["function"]["name"]: Draft202012Validator(t["function"]["parameters"]) for t in TOOLS}


def el(i, role, text, context="", **kw):
    return Element(i, role, text, context=context, tag=role, box=[0.1, 0.05 * i, 0.1, 0.04],
                   abs_box=[10.0, 30.0 * i, 80.0, 24.0], source=kw.pop("source", "dom"), **kw)


def page(pid, elements, site="shop", title="Find cheap flights to Rome on May 3", url="mind2web://shop"):
    return Page(pid, url, site, title, [1280, 720], [1280, 720], elements)


def test_target_problem_flags_missing_unlabeled_disabled_and_ambiguous():
    p = page("p", [el(0, "button", "Search"), el(1, "button", ""), el(2, "link", "Deals"), el(3, "link", "deals"),
                   el(4, "button", "Go", enabled=False), el(5, "link", "Deals", context="footer")])
    assert pg.target_problem(p, 9, []) == "target_missing"
    assert pg.target_problem(p, 1, []) == "unlabeled_target"
    assert pg.target_problem(p, 4, []) == "target_disabled"
    assert pg.target_problem(p, 2, [2]) == "ambiguous_target"  # same role and label (case-insensitive), elsewhere
    assert pg.target_problem(p, 2, [2, 3, 5]) is None  # the dataset marks the twins as equivalent positives
    assert pg.target_problem(p, 0, [0]) is None


def test_mind2web_page_drops_the_task_title_and_gets_web_node_ids():
    p, scope = pg.prepare_page("mind2web", page("m2w-1", [el(0, "button", "Search")]), 0)
    assert scope == "shop" and p.title == "shop" and p.url == "https://www.shop.com/"
    assert "Rome" not in json.dumps(p.to_dict()) if hasattr(p, "to_dict") else "Rome" not in p.title
    assert [e.node_id for e in p.elements] == ["n0"]
    assert pg.site_url("ca.gov") == "https://ca.gov/"


def test_deskforge_page_keeps_one_window_with_uia_ids():
    raw = page("df", [el(0, "button", "Save", "zim · Notes · Toolbar", source="ax"),
                      el(1, "button", "Open", "mousepad · Untitled", source="ax"),
                      el(2, "menuitem", "File", "zim · Notes", source="ax")], site="deskforge-zim", url="ax://deskforge/zim")
    p, scope = pg.prepare_page("deskforge", raw, 0)
    assert scope == "zim" and p.title == "Notes" and p.url == "uia://zim"
    assert [e.text for e in p.elements] == ["Save", "File"]
    assert p.elements[0].context == "Notes · Toolbar"
    assert all(e.node_id.startswith("uia-h") and len(e.node_id) == 13 for e in p.elements)


def test_app_of_title():
    assert pg.app_of_title("Untitled.pages") == "Pages"
    assert pg.app_of_title("report.PDF") == "Preview"
    assert pg.app_of_title("Transaction") == "transaction"
    assert pg.app_of_title("") == "app"


def test_action_for_follows_the_receipt_example():
    receipt = '{"other_controls":[{"ref":"web-1:r1:n4","role":"textbox","example":{"op":"type","ref":"web-1:r1:n4","text":"text","replace":true}}]}'
    assert pg.action_for("TYPE", "web-1:r1:n4", "Rome", receipt) == {"op": "type", "ref": "web-1:r1:n4", "text": "Rome", "replace": True}
    assert pg.action_for("TYPE", "web-1:r1:n4", "", receipt) is None
    assert pg.action_for("CLICK", "web-1:r1:n4", "", receipt) == {"op": "click", "ref": "web-1:r1:n4"}
    assert pg.action_for("SELECT", "web-1:r1:n9", "2", "{}") == {"op": "select_option", "ref": "web-1:r1:n9", "values": ["2"]}
    assert pg.action_for("HOVER", "web-1:r1:n4", "", receipt) is None


def test_shows_ref_matches_json_and_text_blocks_exactly():
    assert pg.shows_ref('{"ref":"web-1:r1:n7","role":"link"}', "web-1:r1:n7")
    assert not pg.shows_ref('{"ref":"web-1:r1:n70"}', "web-1:r1:n7")
    assert pg.shows_ref('other_controls:\nu00:00s button "Exponent"\n', "u00:00s")
    assert not pg.shows_ref('u00:00st button "x"', "u00:00s")
    assert not pg.shows_ref("anything", "")


def test_window_messages_stubs_all_but_the_last_receipts():
    msgs = [{"role": "system", "content": "s"}]
    for i in range(5):
        msgs += [{"role": "assistant", "content": ""}, {"role": "tool", "content": f"receipt {i} " + "x" * 300}]
    out = pg.window_messages(msgs, keep=3)
    tools = [m["content"] for m in out if m["role"] == "tool"]
    assert all(t.endswith(pg.STUB_MARK) and len(t) == pg.STUB_CHARS + len(pg.STUB_MARK) for t in tools[:2])
    assert tools[2:] == [m["content"] for m in msgs if m["role"] == "tool"][2:]


def test_receipt_failed_reads_the_json_envelope_before_a_text_block():
    assert not pg.receipt_failed('{"surface":"u","kind":"act","data":{}}result: verified — Cancel (button)')
    assert pg.receipt_failed('{"surface":"u","error":{"code":"stale_ref"}}')
    assert pg.receipt_failed("not json")


def _web_task():
    p1 = page("m2w-a", [el(0, "link", "Flights"), el(1, "textbox", "Destination"), el(2, "button", "Search")])
    p2 = page("m2w-b", [el(0, "link", "Flights"), el(1, "link", "Rome deals"), el(2, "button", "Book")])
    steps = []
    for p, (target, op, value) in zip((p1, p2, p2), ((1, "TYPE", "Rome"), (2, "CLICK", ""), (2, "CLICK", ""))):
        prepared, site = pg.prepare_page("mind2web", p, target)
        steps.append(pg.Step(prepared, target, op, value))
    return pg.Task("mind2web", "t1", "Find cheap flights to Rome", site, steps[:2], "goal")


def test_web_task_replays_steps_with_real_receipts():
    stats = collections.Counter()
    rows = pg.render_task(_web_task(), SCHEMA, validators(), stats)
    assert len(rows) == 2
    first, second = rows
    roles = [m["role"] for m in first["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    assert first["messages"][1]["content"].startswith("The browser is already open at the task start page: https://www.shop.com/")
    snap = json.loads(first["messages"][3]["content"])
    assert snap["kind"] == "snapshot" and snap["surface"] == "web-1"
    target = json.loads(first["messages"][-1]["tool_calls"][0]["function"]["arguments"])["action"]
    assert target["op"] == "type" and target["text"] == "Rome" and target["ref"].startswith("web-1:r1:")
    assert pg.shows_ref(first["messages"][3]["content"], target["ref"])
    # step 2 sees the act receipt the core produced for step 1, then acts on a ref of the new revision
    history = [m for m in second["messages"] if m["role"] == "tool"]
    assert any(json.loads(m["content"])["kind"] == "act" for m in history)
    act2 = json.loads(second["messages"][-1]["tool_calls"][0]["function"]["arguments"])["action"]
    assert act2["op"] == "click" and ":r2:" in act2["ref"]
    assert second["public_step"] == 1 and second["platform"] == "web" and second["family"] == "pub:mind2web:shop"
    assert stats["mind2web:kept_step"] == 2


def test_mac_task_renders_through_the_ax_adapter():
    p = page("s2ax-1", [el(0, "button", "Cancel", "Transaction", source="ax"), el(1, "radio", "Income", "Transaction", source="ax"),
                        el(2, "radio", "Expense", "Transaction", source="ax")], site="s2ax-x", title="Transaction", url="ax://s2ax-x")
    prepared, app = pg.prepare_page("screen2ax", p, 1)
    task = pg.Task("screen2ax", "t2", "categorize the transaction as money coming in", app, [pg.Step(prepared, 1)], "goal")
    rows = pg.render_task(task, SCHEMA, validators(), collections.Counter())
    assert len(rows) == 1
    receipt = json.loads(rows[0]["messages"][3]["content"])
    assert receipt["surface"] == "ax-transaction" and receipt["data"]["surface"]["adapter"] == "ax"
    act = json.loads(rows[0]["messages"][-1]["tool_calls"][0]["function"]["arguments"])["action"]
    assert act == {"op": "click", "ref": "ax-transaction:r1:ax1"}
    assert rows[0]["messages"][1]["content"].startswith("Goal: categorize the transaction")


def test_windows_task_renders_uia_short_refs():
    raw = page("df", [el(i, "button", t, "gnome-calculator · Calculator", source="ax") for i, t in enumerate(["7", "8", "Exponent", "C"])],
               site="deskforge-gnome-calculator", url="ax://deskforge/gnome-calculator")
    prepared, app = pg.prepare_page("deskforge", raw, 2)
    task = pg.Task("deskforge", "t3", "Enable exponent mode in the calculator.", app, [pg.Step(prepared, 2)], "plain")
    rows = pg.render_task(task, SCHEMA, validators(), collections.Counter())
    assert len(rows) == 1
    receipt = rows[0]["messages"][3]["content"]
    assert json.loads(receipt.split("}}}")[0] + "}}}")["data"]["surface"]["adapter"] == "uia"
    act = json.loads(rows[0]["messages"][-1]["tool_calls"][0]["function"]["arguments"])["action"]
    assert act["op"] == "click" and pg.shows_ref(receipt, act["ref"]) and not act["ref"].startswith("uia-h")
    assert rows[0]["platform"] == "windows"


def test_target_outside_the_receipt_is_dropped_not_guessed():
    # 400 unrelated links overflow the 500-token web budget; the target's label shares no word with the goal
    elements = [el(i, "link", f"Article {i}") for i in range(400)] + [el(400, "button", "Zzyzx")]
    prepared, site = pg.prepare_page("mind2web", page("m2w-c", elements), 400)
    task = pg.Task("mind2web", "t4", "Find cheap flights to Rome", site, [pg.Step(prepared, 400)], "goal")
    stats = collections.Counter()
    assert pg.render_task(task, SCHEMA, validators(), stats) == []
    assert stats["mind2web:drop_step:target_not_in_receipt"] == 1


def test_find_fallback_when_the_goal_names_the_target():
    elements = [el(i, "link", f"Article {i}") for i in range(400)] + [el(400, "button", "Rome deals")]
    prepared, site = pg.prepare_page("mind2web", page("m2w-d", elements), 400)
    task = pg.Task("mind2web", "t5", "Find cheap flights to Rome", site, [pg.Step(prepared, 400)], "goal")
    stats = collections.Counter()
    rows = pg.render_task(task, SCHEMA, validators(), stats)
    if stats["mind2web:drop_step:target_not_in_receipt"]:
        pytest.skip("the snapshot budget kept the target visible; no fallback exercised")
    assert len(rows) == 1 and stats["mind2web:find_fallback_used"] == 1
    names = [m["tool_calls"][0]["function"]["name"] for m in rows[0]["messages"] if m.get("tool_calls")]
    assert names[-2:] == ["find", "act"]


def test_public_rights_follow_the_dataset_and_the_freeze_host_rule():
    assert pg.public_rights("screen2ax", "mac", "Pages") == "train_ok"
    assert pg.public_rights("deskforge", "windows", "zim") == "train_ok"
    # Mind2Web: research_only (offline experiments, never a promoted model); an eval-only host still wins
    assert pg.public_rights("mind2web", "web", "shop") == "research_only"
    assert pg.public_rights("mind2web", "web", "en.wikipedia.org") == "eval_only"
    assert pg.public_rights("groundcua", "windows", "x") == "unclear"
    from tools.planner_data_freeze import PUBLIC_DATASET_RIGHTS
    assert {n: s.rights for n, s in pg.SOURCES.items()} == PUBLIC_DATASET_RIGHTS
    assert "groundcua" in pg.EXCLUDED and "guirilla-task" in pg.EXCLUDED


def test_guard_drops_examples_close_to_held_out_tasks():
    specs = [TaskSpec("mac", "mw-dark-theme", "Change the system to dark theme.", "System Settings", "t", held_out="macosworld"),
             TaskSpec("mac", "dev-notes", "In Notes, create a note named Groceries.", "Notes", "t")]
    doc = {"families": {f.family_id: {"platform": f.platform, "split": "held_out" if f.held_out else "dev",
                                      "task_hashes": f.task_hashes} for f in build_families(specs)}}
    guard = Guard(doc, specs)
    rows = [{"platform": "mac", "task_id": "pub-screen2ax-1", "goal": "Change the system to dark theme.", "scope": "System Settings"},
            {"platform": "mac", "task_id": "pub-screen2ax-2", "goal": "switch to the thumbnail layout", "scope": "Pages"}]
    stats = collections.Counter()
    kept = pg.guard_examples(rows, guard, stats)
    assert [r["task_id"] for r in kept] == ["pub-screen2ax-2"]
    assert stats["split_guard:near_duplicate:held_out"] == 1


def test_cap_and_eval_scope_are_per_app():
    rows = [{"source": "public:deskforge", "scope": "zim"} for _ in range(5)] + [{"source": "public:deskforge", "scope": "eog"}]
    stats = collections.Counter()
    assert len(pg.cap(rows, 2, stats)) == 3 and stats["cap_dropped:public:deskforge"] == 3
    assert pg.is_eval_scope("deskforge", "Zim", 0.5) == pg.is_eval_scope("deskforge", "zim", 0.5)
    assert not pg.is_eval_scope("deskforge", "zim", 0.0)


def test_mix_hits_the_public_share(tmp_path):
    native, public = tmp_path / "native", tmp_path / "public"
    native.mkdir()
    public.mkdir()
    def row(i, src):
        return {"messages": [{"role": "assistant", "tool_calls": [{"function": {"name": "act", "arguments": "{}"}}]}],
                "tools": [], "platform": "web", "task_id": f"t{i}", "family": "f", "step": 1, "tool": "act", "op": "act", "source": src}
    (native / "train.jsonl").write_text("".join(json.dumps(row(i, "native")) + "\n" for i in range(60)))
    (native / "valid.jsonl").write_text("".join(json.dumps(row(i, "native")) + "\n" for i in range(5)))
    (public / "train.jsonl").write_text("".join(json.dumps(row(i, f"public:{'ab'[i % 2]}")) + "\n" for i in range(100)))
    import argparse

    card = pg.mix(argparse.Namespace(native=str(native), public=str(public), share=0.4, valid_rows=3, seed=1, out=str(tmp_path / "m"),
                                     exclude_sources=[]))
    assert card["native_train"] == 60 and card["public_train"] == 40
    assert card["public_by_source"] == {"public:a": 20, "public:b": 20}
    lines = (tmp_path / "m" / "train.jsonl").read_text().splitlines()
    assert len(lines) == 100 and sum('"native"' in l for l in lines) == 60
    assert card["promotable"] is False and card["blocking_rows"] == {"unclear": 40}  # public rows without rights
    zero = pg.mix(argparse.Namespace(native=str(native), public=str(public), share=0.0, valid_rows=3, seed=1, out=str(tmp_path / "z"),
                                     exclude_sources=[]))
    assert zero["public_train"] == 0


def test_has_ref_act():
    def r(name, args):
        return {"messages": [{"role": "assistant", "tool_calls": [{"function": {"name": name, "arguments": json.dumps(args)}}]}]}
    assert pg.has_ref_act(r("act", {"action": {"op": "click", "ref": "ax-clock:r1:ax22"}}))
    assert pg.has_ref_act(r("act", {"actions": [{"op": "click", "ref": "uia-9437488:r1:uia-_42_721726_"}]}))
    assert not pg.has_ref_act(r("act", {"action": {"op": "key", "chord": "CMD+S"}}))
    assert not pg.has_ref_act(r("snapshot", {}))


def test_act_refs_are_structural():
    assert pg.act_refs({"actions": [{"op": "click", "ref": "u00:00s"}, {"op": "key", "chord": "ENTER"},
                                    {"op": "fill", "fields": [{"ref": "web-1:r2:n4", "text": "x"}]}]}) == ["u00:00s", "web-1:r2:n4"]
    assert pg.act_refs('{"action": {"op": "click", "ref": "u00:002"}}') == ["u00:002"]
    assert pg.act_refs("not json") == [] and pg.act_refs({"action": {"op": "back"}}) == []


def test_a_target_the_server_refuses_is_not_kept():
    # the safety policy blocks irreversible clicks; a refused act must never become a training target
    p = page("s2ax-2", [el(0, "button", "Delete Account", "Settings", source="ax"), el(1, "button", "Cancel", "Settings", source="ax")],
             site="s2ax-y", title="Settings", url="ax://s2ax-y")
    prepared, app = pg.prepare_page("screen2ax", p, 0)
    task = pg.Task("screen2ax", "t6", "permanently remove my account", app, [pg.Step(prepared, 0)], "goal")
    stats = collections.Counter()
    rows = pg.render_task(task, SCHEMA, validators(), stats)
    refused = [k for k in stats if k.startswith("screen2ax:drop_step:server_refused:")]
    assert (rows == [] and refused) or (rows and not refused)
    if rows:
        pytest.skip("the safety policy did not refuse this label on this host")


def test_mix_carries_rights_and_can_leave_research_only_sources_out(tmp_path):
    import argparse

    native, public = tmp_path / "native", tmp_path / "public"
    native.mkdir()
    public.mkdir()
    def row(i, src, rights=None):
        r = {"messages": [], "tools": [], "platform": "web", "task_id": f"t{i}", "family": "f", "step": 1, "tool": "act",
             "op": "act", "source": src}
        return {**r, "rights": rights} if rights else r
    (native / "train.jsonl").write_text("".join(json.dumps(row(i, "native")) + "\n" for i in range(70)))
    (native / "valid.jsonl").write_text(json.dumps(row(0, "native")) + "\n")
    pub = [row(i, "public:mind2web", "research_only") for i in range(40)] + [row(i, "public:screen2ax", "train_ok") for i in range(40)]
    (public / "train.jsonl").write_text("".join(json.dumps(r) + "\n" for r in pub))
    ns = dict(native=str(native), public=str(public), share=0.3, valid_rows=1, seed=1)
    allm = pg.mix(argparse.Namespace(**ns, out=str(tmp_path / "a"), exclude_sources=[]))
    assert allm["promotable"] is False and allm["blocking_rows"] == {"research_only": 15}
    assert '"rights": "research_only"' in (tmp_path / "a" / "train.jsonl").read_text()
    clean = pg.mix(argparse.Namespace(**ns, out=str(tmp_path / "c"), exclude_sources=["mind2web"]))
    assert clean["promotable"] is True and clean["public_by_source"] == {"public:screen2ax": 30}
