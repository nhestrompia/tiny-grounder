import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from tools import canary
from tools.canary import Attempt, Prepared, Target, Task, run_task, summarize
from tools.canary_web import (
    ACTIVE_IDS, HELDOUT_SELECTION_REASONS, HELDOUT_TASKS, HELDOUT2_SELECTION_REASONS, HELDOUT2_TASKS, TUNE_TASKS,
    load_configs, response_matches, route, route_matches, split_ids, terminal_prompts,
)


def test_task_registry_has_expanded_surface_slices():
    specs = canary.task_set()
    assert len({task.id for task in specs}) == len(specs) == 70
    assert sum(task.surface == "web" and task.status != "pending" for task in specs) == 50
    assert sum(task.surface == "macos" and task.status != "pending" for task in specs) == 15
    assert sum(task.surface == "windows" and task.status != "pending" for task in specs) == 5
    assert sum(task.status == "pending" for task in specs) == 0
    assert all(task.status == "not-live-verified" for task in specs if task.surface == "windows")
    assert len(ACTIVE_IDS) == 45
    ax_gap = {task.id for task in specs if task.ax_gap_slice}
    assert ax_gap == {
        "mac-fixture-icon-bold", "mac-fixture-icon-brush", "mac-fixture-icon-star", "mac-fixture-icon-tag",
        "mac-fixture-icon-share", "mac-fixture-icon-archive", "mac-fixture-icon-grid", "mac-fixture-icon-pulse",
    }
    assert {task.gap_type for task in specs if task.ax_gap_slice} == {"unnamed", "absent"}
    assert {"mac-safari-bookmarks-sidebar", "mac-vscode-search-panel", "mac-finder-gallery-view"}.isdisjoint(
        task.id for task in specs
    )


def test_webarena_task_groups_are_disjoint_and_stratified():
    tune = {task.id for task in TUNE_TASKS}
    heldout = {task.id for task in HELDOUT_TASKS}
    heldout2 = {task.id for task in HELDOUT2_TASKS}
    assert tune == {"wa-25", "wa-43", "wa-204", "wa-238", "wa-269"}
    assert len(heldout) == 20 and not tune & heldout
    assert len(heldout2) == 20 and not tune & heldout2 and not heldout & heldout2
    assert set(HELDOUT_SELECTION_REASONS) == heldout
    assert set(HELDOUT2_SELECTION_REASONS) == heldout2
    assert "wa-793" not in heldout | heldout2  # cart-changing objective; dev membership alone is not sufficient
    assert not (heldout | heldout2) & {"wa-25", "wa-121", "wa-241", "wa-289"}  # smoke-exposed development IDs
    categories = [task.category for task in HELDOUT_TASKS]
    assert {name: categories.count(name) for name in sorted(set(categories))} == {
        "admin-grid": 4, "aggregation-sort": 5, "filter-heavy": 4, "navigation-url": 4, "string-answer": 3,
    }
    categories2 = [task.category for task in HELDOUT2_TASKS]
    assert {name: categories2.count(name) for name in sorted(set(categories2))} == {
        "admin-grid": 4, "aggregation-sort": 5, "filter-heavy": 3, "navigation-url": 4, "string-answer": 4,
    }
    assert {task.id for task in HELDOUT2_TASKS if task.category == "string-answer"} == {
        "wa-146", "wa-233", "wa-335", "wa-336",
    }
    assert all(task.app in {"shopping", "shopping-admin"} for task in HELDOUT2_TASKS)
    navigation = {"wa-274", "wa-284", "wa-300", "wa-325", "wa-704"}
    sites_types = [(task.app, "navigate" if task.id in navigation else "retrieve") for task in HELDOUT_TASKS]
    assert sum(site == "shopping-admin" and kind == "retrieve" for site, kind in sites_types) == 8
    assert sum(site == "shopping" and kind == "retrieve" for site, kind in sites_types) == 7
    assert sum(site == "shopping" and kind == "navigate" for site, kind in sites_types) == 4
    assert sum(site == "shopping-admin" and kind == "navigate" for site, kind in sites_types) == 1
    navigation2 = {"wa-275", "wa-285", "wa-301", "wa-326", "wa-705"}
    sites_types2 = [(task.app, "navigate" if task.id in navigation2 else "retrieve") for task in HELDOUT2_TASKS]
    assert sum(site == "shopping-admin" and kind == "retrieve" for site, kind in sites_types2) == 8
    assert sum(site == "shopping" and kind == "retrieve" for site, kind in sites_types2) == 7
    assert sum(site == "shopping" and kind == "navigate" for site, kind in sites_types2) == 4
    assert sum(site == "shopping-admin" and kind == "navigate" for site, kind in sites_types2) == 1


def test_task_group_listing_is_offline_and_repeatable(capsys):
    assert canary.main(["--list", "--task-group", "heldout"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 20
    assert all(line.split("\t")[1:3] == [task_group, category] for line, task_group, category in zip(
        lines, ["heldout"] * 20, [task.category for task in HELDOUT_TASKS], strict=True,
    ))
    assert canary.main(["--list", "--task-group", "heldout2"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 20
    assert all(line.split("\t")[1:3] == [task_group, category] for line, task_group, category in zip(
        lines, ["heldout2"] * 20, [task.category for task in HELDOUT2_TASKS], strict=True,
    ))
    assert canary.main(["--list", "--task-group", "tune", "--task-group", "heldout"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == 25
    assert canary.main(["--list", "--task-group", "tune", "--task-group", "heldout", "--task-group", "heldout2"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == 45
    with pytest.raises(SystemExit):
        canary.main(["--list", "--task-group", "heldout", "--task-group", "not-a-group"])


def provisioned_webarena_root() -> Path:
    return Path(os.environ.get("CANARY_WEBARENA_ROOT", canary.REPO / "runs/webarena"))


def test_heldout_ids_are_membership_checked_against_the_frozen_dev_split():
    split = provisioned_webarena_root() / "split/split.json"
    if not split.is_file():
        pytest.skip("requires the ignored frozen WebArena split manifest")
    heldout = {int(task.id.removeprefix("wa-")) for task in HELDOUT_TASKS}
    # Validate integer ID membership only: dev membership and pilot exclusion, never the locked test split.
    assert heldout <= split_ids(split, "dev") - split_ids(split, "pilot_exposed")


def test_heldout2_ids_are_membership_checked_against_the_frozen_dev_split():
    split = provisioned_webarena_root() / "split/split.json"
    if not split.is_file():
        pytest.skip("requires the ignored frozen WebArena split manifest")
    heldout2 = {int(task.id.removeprefix("wa-")) for task in HELDOUT2_TASKS}
    # Validate integer ID membership only: dev membership and pilot exclusion, never the locked test split.
    assert heldout2 <= split_ids(split, "dev") - split_ids(split, "pilot_exposed")


@pytest.mark.parametrize("group,tasks", (("heldout", HELDOUT_TASKS), ("heldout2", HELDOUT2_TASKS)))
def test_heldout_dry_run_selection_passes_verifier_controls_without_an_agent(
    tmp_path, monkeypatch, group, tasks,
):
    from tools import canary_web

    seen = []

    @contextmanager
    def setup(task, *_args, **_kwargs):
        seen.append(task.id)
        yield Prepared(
            "prompt", lambda attempt: attempt.answer == "solved", lambda: Attempt(answer="solved"), "fake",
        )

    def forbidden(*_args, **_kwargs):
        pytest.fail("a dry run started an agent")

    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(canary, "REPO", tmp_path)
    monkeypatch.setattr(canary_web, "prepare_web", setup)
    monkeypatch.setattr(canary, "run_arm", forbidden)
    assert canary.main(["--dry-run", "--task-group", group, "--webarena-root", str(tmp_path)]) == 0
    assert seen == [task.id for task in tasks]
    rows = [json.loads(line) for line in next(tmp_path.rglob("results.jsonl")).read_text().splitlines()]
    task_rows = [row for row in rows if row["type"] == "task"]
    assert len(task_rows) == 20
    assert all(row["status"] == "passed" and row["mode"] == "dry-run" for row in task_rows)
    assert {row["task_group"] for row in task_rows} == {group}
    assert not any(row.get("agent") for row in task_rows)


def test_heldout_verifier_controls_match_their_development_configs_offline():
    root = provisioned_webarena_root()
    if not (root / "webarena-verified/assets/dataset/webarena-verified.json").is_file():
        pytest.skip("requires the ignored WebArena-Verified development dataset")
    from tools.webarena import resolve

    ids = {int(task.id.removeprefix("wa-")) for task in HELDOUT_TASKS}
    configs = load_configs(root, ids)
    assert len(configs) == 20
    assert len({str(config["intent_template_id"]) for config in configs.values()}) == 20
    for tid, config in configs.items():
        evaluator, *navigation = config["eval"]
        expected_url = route(navigation[0]) if navigation else ""
        ignored = (navigation[0].get("ignored_query_params_patterns") or []) if navigation else []

        def verify(attempt):
            return response_matches(attempt, evaluator) and (
                not expected_url or route_matches(attempt.final_url, expected_url, ignored)
            )

        oracle = Attempt(
            answer=dict(evaluator["expected"]), final_url=expected_url or resolve(config["start_urls"][0]), done=True,
        )
        kind = evaluator["expected"]["task_type"]
        negative = {
            "task_type": kind, "status": "SUCCESS",
            "retrieved_data": None if expected_url else [], "error_details": None,
        }
        start = Attempt(answer=negative, final_url=resolve(config["start_urls"][0]), done=True)
        assert verify(oracle), tid
        assert not verify(start), tid
        for check in navigation:
            assert str(check["expected"].get("http_method", "GET")).upper() == "GET"
            assert check["expected"].get("post_data") is None
            assert check["expected"].get("event_type") != "modification"


def test_fixture_icon_declared_labels_are_safe_and_truly_unnamed():
    from grounder_tool.server.safety import SafetyPolicy
    from tools.canary_desktop import ICON_GAP_TASKS

    policy = SafetyPolicy.default()
    for task_id, (key, menu_title, visual) in ICON_GAP_TASKS.items():
        for text in (key, menu_title, visual):
            assert policy.match(text, surface_kind="desktop", app="GrounderFixture") is None, (task_id, text)
    swift = (canary.REPO / "grounder/extract/macos/Fixtures/GrounderFixture/Sources/GrounderFixture/main.swift").read_text()
    icon_start = swift.index('let symbols = [')
    icon_end = swift.index('let canvas = IconCanvas()', icon_start)
    icon_source = swift[icon_start:icon_end]
    assert "setAccessibilityHelp" not in icon_source
    assert "setAccessibilityLabel(nil)" in icon_source
    assert 'setAccessibilityLabel(\"' not in icon_source
    assert "archivebox" in icon_source and "trash" not in icon_source


def test_web_terminal_prompt_uses_result_for_grounder_and_answer_for_comparators():
    result_prompt, legacy_prompt = terminal_prompts("Find rows.", "retrieve", '{"type":"array"}')
    assert 'done(result={"answered": ...})' in result_prompt
    assert 'task_type (retrieve)' in result_prompt and 'retrieved_data' in result_prompt
    assert "done(answer=...)" not in result_prompt
    assert "done(answer=...)" in legacy_prompt and 'done(result={"answered"' not in legacy_prompt


def test_arm_order_is_seeded_per_agent_task_pair():
    arms = ("tiny-grounder", "tiny-grounder-oracle", "screenshot-only")
    first = canary.shuffled_arm_order(42, "codex:model", "mac-fixture", arms)
    assert first == canary.shuffled_arm_order(42, "codex:model", "mac-fixture", arms)
    assert sorted(first) == sorted(arms)
    orders = {tuple(canary.shuffled_arm_order(42, "codex:model", task, arms))
              for task in ("mac-fixture", "mac-preview-markup", "wa-25", "wa-43")}
    assert len(orders) > 1
    assert first != canary.shuffled_arm_order(43, "codex:model", "mac-fixture", arms)


@pytest.mark.parametrize("count", (2, 3, 4))
def test_balanced_arm_order_has_exact_positional_balance(count):
    arms = tuple(f"arm-{index}" for index in range(count))
    orders = [canary.balanced_arm_order(42, "agent", "slice", arms, repeat, 0) for repeat in range(count)]
    for arm in arms:
        assert sorted(order.index(arm) for order in orders) == list(range(count))
    assert all(order == list(arms) for order in orders) is False


def test_balanced_arm_order_varies_across_tasks_without_reverse_cancellation():
    arms = ("a", "b", "c")
    orders = [canary.balanced_arm_order(42, "agent", "slice", arms, 0, index) for index in range(3)]
    assert len({tuple(order) for order in orders}) == 3
    first = canary.balanced_arm_order(42, "agent", "slice", ("a", "b"), 0, 0)
    second = canary.balanced_arm_order(42, "agent", "slice", ("a", "b"), 1, 0)
    assert first == list(reversed(second)) and first != second


def test_applicable_arms_excludes_menu_only_fixture_and_scopes_label_oracle():
    arms = ("tiny-grounder", canary.LABEL_ORACLE_ARM, "screenshot-only")
    fixture_menu = Task("mac-fixture", "macos", "fixture", "check")
    gap = Task("mac-fixture-icon-star", "macos", "fixture", "check", ax_gap_slice=True, gap_type="unnamed")
    web = Task("wa-25", "web", "shop", "check")
    assert canary.applicable_arms(fixture_menu, arms) == ("tiny-grounder",)
    assert canary.applicable_arms(gap, arms) == arms
    assert canary.applicable_arms(web, arms) == ("tiny-grounder", "screenshot-only")


def test_cli_dry_run_uses_no_agent_and_runs_both_verifier_controls(tmp_path, monkeypatch):
    from tools import canary_desktop

    events = []

    @contextmanager
    def setup(task, *_):
        events.append(("setup", task.id))
        try:
            def verify(attempt):
                events.append(("verify", attempt.answer))
                return attempt.answer == "solved"

            yield Prepared("prompt", verify, lambda: Attempt(answer="solved"), "fake")
        finally:
            events.append(("cleanup", task.id))

    def forbidden(*_, **__):
        pytest.fail("a dry run started an agent")

    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(canary, "REPO", tmp_path)
    monkeypatch.setattr(canary_desktop, "prepare_desktop", setup)
    monkeypatch.setattr(canary, "run_arm", forbidden)
    assert canary.main(["--dry-run", "--task", "mac-fixture"]) == 0
    result, summary = [json.loads(line) for line in next(tmp_path.rglob("results.jsonl")).read_text().splitlines()]
    assert events == [("setup", "mac-fixture"), ("verify", None), ("verify", "solved"), ("cleanup", "mac-fixture")]
    assert result["untouched_rejected"] and result["oracle_accepted"]
    assert result["verified_success"] is None
    assert summary["attempts"] == 0


def test_cli_multi_arm_run_randomizes_order_and_records_seed(tmp_path, monkeypatch):
    from demo import cli_bench
    from tools import canary_desktop

    calls = []

    @contextmanager
    def setup(task, *_):
        yield Prepared("prompt", lambda attempt: attempt.answer == "solved", lambda: Attempt(), "fake")

    def fake_run_arm(task, ready, *, arm, agent, out, timeout, max_calls):
        calls.append((task.id, arm))
        return Attempt(answer="solved", done=True, input_tokens=5)

    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(canary, "REPO", tmp_path)
    monkeypatch.setattr(canary_desktop, "prepare_desktop", setup)
    monkeypatch.setattr(canary, "run_arm", fake_run_arm)
    code = canary.main([
        "--task", "mac-document", "--agent", "codex:fake", "--arm-seed", "42",
        "--arm", "tiny-grounder", "--arm", "screenshot-only",
    ])
    assert code == 0
    expected = canary.balanced_arm_order(42, "codex:fake", "macos:general", ("tiny-grounder", "screenshot-only"))
    assert calls == [("mac-document", arm) for arm in expected]
    rows = [json.loads(line) for line in next(tmp_path.rglob("results.jsonl")).read_text().splitlines()]
    task_rows = [row for row in rows if row["type"] == "task"]
    assert [row["arm"] for row in task_rows] == expected
    assert all(row["arm_order"] == expected and row["arm_order_seed"] == 42 for row in task_rows)
    assert [row["arm_order_index"] for row in task_rows] == [0, 1]
    assert {row["arm"] for row in rows if row["type"] == "summary"} == set(expected)


def test_cli_web_repeat_shares_one_fresh_auth_state_across_arms(tmp_path, monkeypatch):
    from tools import canary_web

    shared = []

    @contextmanager
    def setup(task, root, *, oracle_setup=None, auth=None):
        shared.append(auth)
        yield Prepared("prompt", lambda attempt: attempt.answer == "solved", lambda: Attempt(), "fake")

    def fake_run_arm(task, ready, *, arm, agent, out, timeout, max_calls):
        return Attempt(answer="solved", done=True, input_tokens=5)

    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(canary, "REPO", tmp_path)
    monkeypatch.setattr(canary_web, "prepare_web", setup)
    monkeypatch.setattr(canary, "run_arm", fake_run_arm)
    code = canary.main([
        "--task", "wa-43", "--agent", "codex:fake", "--repeats", "2",
        "--arm", "tiny-grounder", "--arm", "pw-mcp", "--webarena-root", str(tmp_path),
    ])
    assert code == 0
    assert len(shared) == 4
    first_repeat, second_repeat = shared[:2], shared[2:]
    assert first_repeat[0] is first_repeat[1]
    assert second_repeat[0] is second_repeat[1]
    assert first_repeat[0] is not second_repeat[0]
    assert first_repeat[0].path != second_repeat[0].path
    assert {auth.site for auth in shared} == {"shopping_admin"}


def test_invalid_auth_setup_is_invalid_not_a_scored_failure():
    calls = []

    @contextmanager
    def setup(_):
        raise canary.InvalidAuth(
            "shopping_admin storage state failed fresh-context validation: admin login form is visible"
        )
        yield

    def runner(*_):
        calls.append(True)
        return Attempt(done=True)

    row = run_task(Task("task", "web", "fake", "fake"), setup, runner, "pw-mcp")
    assert row["status"] == "invalid"
    assert row["verified_success"] is False
    assert row["failure_class"] == "harness or isolation"
    assert row["failure_class_source"] == "deterministic"
    assert "admin login form is visible" in row["invalid_reason"]
    assert calls == []
    totals = summarize([row], "pw-mcp")
    assert (totals["attempts"], totals["invalid_attempts"], totals["verified_successes"]) == (0, 1, 0)


def test_storage_state_validation_scopes_local_cookies_without_reading_values():
    from tools.canary_web import storage_state_problem

    def document(domain="localhost", origins=None):
        return {
            "cookies": [{"name": "session", "domain": domain, "path": "/", "value": "not inspected"}],
            "origins": [] if origins is None else origins,
        }

    assert storage_state_problem(document(), "shopping_admin") is None
    assert storage_state_problem(document(origins=[{"origin": "http://localhost:7780", "localStorage": []}]),
                                 "shopping_admin") is None
    assert "no cookies" in storage_state_problem({"cookies": [], "origins": []}, "shopping")
    assert "non-local" in storage_state_problem(document("example.com"), "shopping")
    assert "unexpected origin" in storage_state_problem(
        document(origins=[{"origin": "https://example.com", "localStorage": []}]), "shopping_admin",
    )
    assert "malformed" in storage_state_problem({"cookies": [{"domain": "localhost"}], "origins": []}, "shopping")


def test_shared_auth_is_refreshed_once_and_revalidated_before_each_arm(tmp_path, monkeypatch):
    from tools import canary_web

    writes = []
    validations = []

    def fake_write(browser, site, path):
        writes.append((browser, site))
        path.write_text(json.dumps({"cookies": [{"name": "session", "domain": "localhost"}], "origins": []}))

    def fake_validate(browser, site, path):
        validations.append((browser, site, path))

    monkeypatch.setattr(canary_web, "write_fresh_login_state", fake_write)
    monkeypatch.setattr(canary_web, "validate_auth_state", fake_validate)
    browser = object()
    auth = canary_web.WebArenaAuthShare("shopping_admin", tmp_path / "state.json")
    first = canary_web.ensure_webarena_auth(browser, auth)
    second = canary_web.ensure_webarena_auth(browser, auth)
    assert first == second == auth.path
    assert writes == [(browser, "shopping_admin")]
    assert validations == [
        (browser, "shopping_admin", auth.path),
        (browser, "shopping_admin", auth.path),
    ]


def test_shared_auth_failure_is_sticky_and_does_not_retry_mid_repeat(tmp_path, monkeypatch):
    from tools import canary_web

    writes = []

    def fake_write(browser, site, path):
        writes.append(site)
        raise canary.InvalidAuth("shopping_admin login did not reach an authenticated page")

    monkeypatch.setattr(canary_web, "write_fresh_login_state", fake_write)
    auth = canary_web.WebArenaAuthShare("shopping_admin", tmp_path / "state.json")
    for _ in range(2):
        with pytest.raises(canary.InvalidAuth, match="did not reach an authenticated page"):
            canary_web.ensure_webarena_auth(object(), auth)
    assert writes == ["shopping_admin"]


def test_dry_run_fails_when_the_start_already_passes():
    @contextmanager
    def setup(_):
        yield Prepared("prompt", lambda _: True, lambda: Attempt(done=True), "fake")

    row = run_task(Task("task", "macos", "fake", "fake"), setup, None, "tiny-grounder")
    assert row["status"] == "failed"
    assert row["untouched_rejected"] is False


def test_runner_verifies_attempts_and_counts_failed_tokens_without_counting_pending():
    task = Task("task", "web", "fake", "fake")

    @contextmanager
    def setup(_):
        yield Prepared("prompt", lambda attempt: attempt.answer == "oracle", lambda: Attempt(), "fake")

    arm = "pw-mcp"
    good = run_task(task, setup, lambda *_: Attempt("oracle", done=True, input_tokens=20, tool_calls=2), arm)
    bad = run_task(task, setup, lambda *_: Attempt("oracle", input_tokens=30, tool_calls=3,
                                                 failure_class="bad budget compression"), arm)
    pending = run_task(Task("pending", "web", "fake", "fake", "pending"), setup, None, arm)
    assert (good["verified_success"], good["input_tokens_per_success"], good["tool_calls"]) == (True, 20, 2)
    assert (bad["verified_success"], bad["failure_class"], bad["failure_class_source"]) == (
        False, "bad budget compression", "reviewed",
    )
    assert pending["status"] == "pending"
    totals = summarize([good, bad, pending], arm)
    assert (totals["verified_successes"], totals["input_tokens_per_success"]) == (1, 50)
    assert totals["failure_classes"]["web:general"]["bad budget compression"] == 1
    assert summarize([good, {**bad, "input_tokens": None}], arm)["input_tokens_per_success"] is None


def test_arm_error_cleans_up_and_does_not_leak_exception_message():
    cleaned = []

    @contextmanager
    def setup(_):
        try:
            yield Prepared("prompt", lambda _: True, lambda: Attempt(), "fake")
        finally:
            cleaned.append(True)

    def crash(*_):
        raise RuntimeError("private benchmark payload")

    row = run_task(Task("task", "web", "fake", "fake"), setup, crash, "tiny-grounder")
    assert cleaned == [True]
    assert row["status"] == "error"
    assert row["error"] == "RuntimeError"
    assert row["verified_success"] is None


@pytest.mark.parametrize("arm,module", [
    ("tiny-grounder", "grounder_tool.server.mcp_app"), ("pw-mcp", "demo.mcp_server"),
    ("tiny-grounder-oracle", "grounder_tool.server.mcp_app"),
])
def test_web_arm_reads_cli_usage_and_server_receipt_without_launching_a_cli(tmp_path, monkeypatch, arm, module):
    from demo import cli_bench

    oracle_path = tmp_path / "relevance-oracle.json"

    def fake_agent(command, _cwd, _timeout, _env, log):
        assert command[0] == "codex"
        assert any(module in arg for arg in command)
        assert any("--relevance-oracle" in arg and str(oracle_path) in arg for arg in command) == (arm == canary.ORACLE_ARM)
        if arm in canary.GROUNDER_ARMS:
            assert any("http://localhost:8023" in arg for arg in command)
        log.write_text(json.dumps({
            "type": "summary", "done_called": True, "answer_ok": True, "calls": 3,
            "final_url": "http://localhost:7770/example", "answer": "fake result",
            "images": 2, "image_bytes": 4096, "image_tokens_est": 1180,
        }), encoding="utf-8")
        events = [
            {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": cli_bench.SERVER_NAME, "tool": "done"}},
            {"type": "turn.completed", "usage": {"input_tokens": 120, "cached_input_tokens": 20}},
        ]
        return "\n".join(map(json.dumps, events)), "", 0, False

    monkeypatch.setattr(cli_bench, "run_agent", fake_agent)
    task = Task("fake", "web", "fake", "fake")
    prepared = Prepared("prompt", lambda _: False, lambda: Attempt(), "fake",
                        start_url="http://localhost:7770/", relevance_oracle=oracle_path,
                        allowed_origins=("http://localhost:8023",))
    attempt = canary.run_arm(task, prepared, arm=arm, agent=cli_bench.parse_agent("codex:fake"), out=tmp_path,
                             timeout=1, max_calls=5)
    assert (attempt.valid, attempt.done, attempt.answer) == (True, True, "fake result")
    assert (attempt.input_tokens, attempt.tool_calls, attempt.final_url) == (120, 3, "http://localhost:7770/example")
    assert (attempt.screenshot_calls, attempt.screenshot_image_bytes, attempt.screenshot_tokens_est) == (2, 4096, 1180)


def synthetic_claude_stdout(calls: list[tuple[str, str, str, bool]]) -> str:
    events = [{"type": "system", "subtype": "init", "tools": ["mcp__ui__open", "mcp__ui__done"]}]
    for call_id, name, result, is_error in calls:
        events.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": call_id, "name": name, "input": {}},
        ]}})
        result_event = {"type": "tool_result", "tool_use_id": call_id, "content": result}
        if is_error:
            result_event["is_error"] = True
        events.append({"type": "user", "message": {"content": [result_event]}})
    events.append({"type": "result", "is_error": False, "num_turns": 2,
                   "usage": {"input_tokens": 10, "output_tokens": 2}})
    return "\n".join(json.dumps(event) for event in events)


def run_synthetic_claude(tmp_path, monkeypatch, stdout: str):
    from demo import cli_bench

    def fake_agent(_command, _cwd, _timeout, _env, log):
        log.write_text(json.dumps({
            "type": "summary", "done_called": True, "answer_ok": True, "calls": 2, "answer": "correct",
        }), encoding="utf-8")
        return stdout, "", 0, False

    monkeypatch.setattr(cli_bench, "run_agent", fake_agent)
    verified = []

    @contextmanager
    def setup(_):
        def verify(attempt):
            verified.append(attempt)
            return attempt.answer == "correct"

        yield Prepared("prompt", verify, lambda: Attempt(), "fake", start_url="http://localhost:7770/")

    def runner(task, ready):
        return canary.run_arm(task, ready, arm="tiny-grounder", agent=cli_bench.parse_agent("claude:fake"),
                              out=tmp_path, timeout=1, max_calls=5)

    row = run_task(Task("task", "web", "fake", "fake"), setup, runner, "tiny-grounder")
    return row, verified


def test_claude_host_rejected_tool_is_not_foreign_and_verification_runs(tmp_path, monkeypatch):
    stdout = synthetic_claude_stdout([
        ("bad", "open", "<tool_use_error>Error: No such tool available: open</tool_use_error>", True),
        ("good", "mcp__ui__open", "ok", False),
        ("done", "mcp__ui__done", "ok", False),
    ])
    row, verified = run_synthetic_claude(tmp_path, monkeypatch, stdout)
    assert row["status"] == "passed"
    assert row["verified_success"] is True
    assert row["foreign_tools"] == ()
    assert row["rejected_tool_names"] == ("open",)
    assert len(verified) == 1


def test_executed_foreign_tool_stays_invalid_but_verified_state_is_kept(tmp_path, monkeypatch):
    stdout = synthetic_claude_stdout([
        ("foreign", "Bash", "executed", False),
        ("done", "mcp__ui__done", "ok", False),
    ])
    row, verified = run_synthetic_claude(tmp_path, monkeypatch, stdout)
    assert row["status"] == "invalid"
    assert row["verified_success"] is True
    assert row["foreign_tools"] == ("Bash",)
    assert row["rejected_tool_names"] == ()
    assert row["failure_class"] == "harness or isolation"
    assert row["failure_class_source"] == "deterministic"
    assert row["input_tokens_per_success"] is None
    assert row["verification_error"] is None
    assert len(verified) == 1
    totals = summarize([row], "tiny-grounder")
    assert (totals["attempts"], totals["invalid_attempts"], totals["verified_successes"]) == (0, 1, 0)


def test_loader_never_decodes_unselected_records_or_locked_split(tmp_path):
    split = tmp_path / "split"
    dataset = tmp_path / "webarena-verified/assets/dataset"
    split.mkdir()
    dataset.mkdir(parents=True)
    (split / "split.json").write_bytes(b'{"dev":[3,5],"test":[NOT JSON],"pilot_exposed":[5]}')
    (dataset / "webarena-verified.json").write_bytes(
        b'[\n'
        b'  {\n    "sites": ["shopping"],\n    "task_id": 2,\n    \xff not JSON\n  },\n'
        b'  {\n    "sites": ["shopping"],\n    "task_id": 3,\n    "intent": "selected"\n  }\n]\n',
    )
    assert load_configs(tmp_path, {3})[3]["intent"] == "selected"
    for task_id in (2, 5):
        with pytest.raises(ValueError, match="outside the development split"):
            load_configs(tmp_path, {task_id})


def test_retrieval_rejects_missing_extra_and_wrongly_ordered_rows():
    expected = {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": ["River", "Pond"]}

    def check(data, **config):
        return response_matches(Attempt(answer={**expected, "retrieved_data": data}, done=True),
                                {"expected": expected, **config})

    assert check([" pond ", "RIVER"])
    assert not check(["Pond", "River"], ordered=True)
    assert not check(["River"])
    assert not check(["River", "Pond", "Pond"])
    assert not response_matches(Attempt(answer=expected), {"expected": expected})


def test_route_requires_origin_path_and_filter_not_just_success_response():
    expected = "http://localhost:7770/category?price=0-20"
    assert route_matches("http://127.0.0.1:7770/category/?sort=asc&price=0-20", expected, ["^sort$"])
    assert not route_matches("http://localhost:7770/category", expected, [])
    assert not route_matches("http://localhost:7780/category?price=0-20", expected, [])


def test_summary_accounts_for_screenshot_tokens_and_new_failure_classes():
    rows = [
        {
            "mode": "agent", "status": "passed", "surface": "macos", "ax_gap_slice": False,
            "verified_success": True, "input_tokens": 10, "wall_seconds": 1.0, "failure_class": None,
            "screenshot_calls": 2, "screenshot_image_bytes": 1000, "screenshot_tokens_est": 300,
        },
        {
            "mode": "agent", "status": "failed", "surface": "macos", "ax_gap_slice": True,
            "verified_success": False, "input_tokens": 20, "wall_seconds": 2.0,
            "failure_class": "missing structure (absent from AX)",
            "screenshot_calls": 1, "screenshot_image_bytes": 2000, "screenshot_tokens_est": 500,
        },
    ]
    summary = summarize(rows, "screenshot-only")
    assert summary["screenshot_calls"] == 3
    assert summary["screenshot_image_bytes"] == 3000
    assert summary["screenshot_tokens_est"] == 800
    assert summary["failure_classes"]["macos:ax-gap"]["missing structure (absent from AX)"] == 1
    assert "unnamed control" in summary["failure_classes"]["macos:ax-gap"]


def test_wilson_interval_reference_values_and_edges():
    low, high = canary.wilson_interval(1, 4)
    assert low == pytest.approx(0.04558726080970055)
    assert high == pytest.approx(0.6993581574175981)
    assert canary.wilson_interval(0, 5) == (0.0, pytest.approx(0.43448246478317476))
    assert canary.wilson_interval(5, 5) == (pytest.approx(0.5655175352168251), 1.0)
    assert canary.wilson_interval(0, 0) == (None, None)


def test_summary_reports_wilson_intervals_per_task_group():
    def row(group, success, status=None):
        return {
            "mode": "agent", "status": status or ("passed" if success else "failed"), "surface": "web",
            "ax_gap_slice": False, "verified_success": success, "input_tokens": 10, "wall_seconds": 1.0,
            "failure_class": None, "task_group": group,
        }

    rows = [row("tune", True), row("tune", False), row("tune", False), row("tune", False)]
    rows += [row("heldout", True), row("heldout", True), row("heldout", False)]
    rows.append({**row("heldout", False), "status": "invalid", "verified_success": False})
    summary = summarize(rows, "tiny-grounder")
    assert summary["attempts"] == 7
    assert summary["invalid_attempts"] == 1
    assert summary["wilson95"] == {
        "low": pytest.approx(canary.wilson_interval(3, 7)[0]),
        "high": pytest.approx(canary.wilson_interval(3, 7)[1]),
    }
    tune = summary["by_task_group"]["tune"]
    assert (tune["attempts"], tune["verified_successes"], tune["valid_failures"]) == (4, 1, 3)
    assert tune["success_rate"] == 0.25
    assert tune["wilson95"]["low"] == pytest.approx(0.04558726080970055)
    assert tune["wilson95"]["high"] == pytest.approx(0.6993581574175981)
    heldout = summary["by_task_group"]["heldout"]
    assert (heldout["attempts"], heldout["verified_successes"], heldout["valid_failures"]) == (3, 2, 1)
    assert heldout["wilson95"]["low"] == pytest.approx(canary.wilson_interval(2, 3)[0])



def test_native_ax_diagnostic_is_machine_readable_raw_json(tmp_path, monkeypatch):
    import grounder.extract.ax as ax_module

    def fake_run_axdump(args, binary, timeout):
        assert "--window-title" in args and "--pid" in args
        return {"title": "Window", "elements": [{"tag": "AXButton", "text": "", "abs_box": [0, 0, 30, 30]}]}

    monkeypatch.setattr(ax_module, "run_axdump", fake_run_axdump)
    monkeypatch.setattr(sys, "platform", "darwin")
    ready = Prepared(
        "prompt", lambda _: False, lambda: Attempt(), "fake",
        targets=(Target("App", "Window", pid=123),), axdump=tmp_path / "axdump",
    )
    name = canary.save_native_ax_snapshot(ready, tmp_path, "unit")
    payload = json.loads((tmp_path / name).read_text())
    assert payload["s0"]["elements"][0]["tag"] == "AXButton"


def test_invalid_attempts_are_invalid_rows_and_excluded_from_valid_summary():
    task = Task("task", "web", "fake", "fake")

    @contextmanager
    def setup(_):
        yield Prepared("prompt", lambda attempt: False, lambda: Attempt(), "fake")

    invalid = run_task(
        task, setup,
        lambda *_: Attempt(done=False, valid=False, failure_class="harness or isolation", input_tokens=10),
        "tiny-grounder",
    )
    assert invalid["status"] == "invalid"
    assert invalid["failure_class"] == "harness or isolation"
    summary = summarize([invalid], "tiny-grounder")
    assert summary["attempts"] == 0
    assert summary["invalid_attempts"] == 1
    assert summary["verified_successes"] == 0
    assert summary["input_tokens_per_success"] is None


def test_ax_pre_tag_is_skipped_when_target_state_was_reached_without_done(tmp_path, monkeypatch):
    task = Task("mac-fixture-icon-star", "macos", "fixture", "check", ax_gap_slice=True, gap_type="unnamed")

    @contextmanager
    def setup(_):
        yield Prepared("prompt", lambda attempt: True, lambda: Attempt(), "fake", axdump=tmp_path / "axdump")

    def forbidden_failure_snapshot(_ready, _run_dir, name):
        if "failure" in name:
            pytest.fail("failure pre-tagging ran even though the expected target state was reached")
        return None

    monkeypatch.setattr(canary, "save_native_ax_snapshot", forbidden_failure_snapshot)
    row = run_task(task, setup, lambda *_: Attempt(done=False), "tiny-grounder", run_dir=tmp_path)
    assert row["status"] == "failed"
    assert "ax_snapshot_failure" not in row


def test_pre_tag_checks_target_control_and_risky_refusal():
    from tools.canary import pre_tag_ax_failure
    from tools.canary_desktop import FIXTURE_ICON_VISUAL_ORDER

    buttons = [
        {"tag": "AXButton", "text": "", "node_id": f"n{index}", "abs_box": [100 + index * 30, 0, 24, 24]}
        for index, _key in enumerate(FIXTURE_ICON_VISUAL_ORDER)
    ]
    chrome = {"tag": "AXButton", "text": "", "node_id": "close", "abs_box": [1, 1, 12, 12]}
    snapshot = {"s0": {"elements": [chrome, *buttons]}}
    task = Task("mac-fixture-icon-star", "macos", "fixture", "check", ax_gap_slice=True, gap_type="unnamed")
    assert pre_tag_ax_failure(task, snapshot) == "unnamed control"
    assert pre_tag_ax_failure(task, snapshot, risky_action_refusal=True) is None
    labelled = [dict(item) for item in buttons]
    labelled[FIXTURE_ICON_VISUAL_ORDER.index("star")]["text"] = "Star"
    assert pre_tag_ax_failure(task, {"s0": {"elements": labelled}}) is None

    absent = Task("mac-fixture-icon-grid", "macos", "fixture", "check", ax_gap_slice=True, gap_type="absent")
    assert pre_tag_ax_failure(absent, snapshot) == "missing structure (absent from AX)"
    with_target = {"s0": {"elements": [*buttons, {"tag": "AXButton", "text": "grid"}]}}
    assert pre_tag_ax_failure(absent, with_target) is None


def test_custom_web_matcher_reads_result_answer_shape():
    from tools.canary_web import custom_envelope, custom_response_matches

    expected = custom_envelope({"project": "group/demo", "issue_titles": ["One", "Two"]})
    attempt = Attempt(answer=dict(expected), done=True)
    assert custom_response_matches(attempt, expected)
    assert custom_response_matches(Attempt(answer=json.dumps(expected), done=True), expected)
    assert not custom_response_matches(Attempt(answer={**expected, "retrieved_data": None}, done=True), expected)
    bool_expected = custom_envelope({"flag": True})
    assert not custom_response_matches(Attempt(answer=dict(custom_envelope({"flag": 1})), done=True), bool_expected)


def test_type_text_normalization_treats_crlf_as_one_enter():
    from tools.canary_vision_mcp import normalize_typed_text

    assert normalize_typed_text("a\r\nb") == "a\nb"
    assert normalize_typed_text("a", press_enter=True) == "a\n"


def test_windows_type_sequence_escapes_sendkeys_control_characters():
    from tools.canary_vision_mcp import windows_type_sequence

    assert windows_type_sequence("a+z%^~(){}\n") == "a{+}z{%}{^}{~}{(}{)}{{}{}}\n"


@pytest.mark.parametrize("arm,module,visual_flag", [
    ("tiny-grounder-visual", "tools.canary", True),
    ("screenshot-only", "tools.canary_vision_mcp", False),
    (canary.LABEL_ORACLE_ARM, "tools.canary", False),
])
def test_native_visual_arms_select_expected_server_and_policy_flag(tmp_path, monkeypatch, arm, module, visual_flag):
    from demo import cli_bench

    seen = []

    def fake_command(agent, prompt, argv, workdir):
        seen.append((prompt, list(argv)))
        return ["codex"]

    def fake_agent(command, _cwd, _timeout, _env, log):
        log.write_text(json.dumps({"type": "summary", "done_called": True, "calls": 1}), encoding="utf-8")
        return json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1}}), "", 0, False

    monkeypatch.setattr(cli_bench, "codex_command", fake_command)
    monkeypatch.setattr(cli_bench, "run_agent", fake_agent)
    prepared = Prepared(
        "prompt", lambda _: True, lambda: Attempt(), "fake",
        targets=(Target("Preview", "scratch.png", pid=123),), axdump=tmp_path / "axdump",
    )
    attempt = canary.run_arm(
        Task("mac-preview-markup", "macos", "Preview", "fake", ax_gap_slice=True), prepared,
        arm=arm, agent=cli_bench.parse_agent("codex:fake"), out=tmp_path, timeout=1, max_calls=5,
    )
    assert attempt.valid
    prompt, argv = seen[0]
    assert any(module in arg for arg in argv)
    assert ("--visual-fallback" in argv) is visual_flag
    assert ("--label-oracle" in argv) is (arm == canary.LABEL_ORACLE_ARM)
    if arm == "screenshot-only":
        assert "no accessibility tree" in prompt
        assert "click_xy" not in prompt
    elif arm == "tiny-grounder-visual":
        assert "visual fallback" in prompt


def test_visual_fallback_normalizes_retina_window_png_to_logical_viewport():
    pytest.importorskip("PIL")
    from io import BytesIO

    from PIL import Image
    from tools.canary_desktop import normalize_png_to_logical_viewport

    image = Image.new("RGB", (2400, 1600), "white")
    out = BytesIO()
    image.save(out, format="PNG")
    frame = {"viewport": [1200, 800], "image_size": [2400, 1600], "scope": "window"}
    png, shrunk = normalize_png_to_logical_viewport(out.getvalue(), frame)
    from PIL import Image as PILImage
    from io import BytesIO as BIO
    with PILImage.open(BIO(png), formats=["PNG"]) as resized:
        assert resized.size == (1200, 800)
    assert shrunk["viewport"] == [1200, 800]
    assert shrunk["image_size"] == [1200, 800]
    assert shrunk["scope"] == "window"


def test_visual_fallback_enables_click_at_in_adapter_policy_not_only_core():
    from grounder_tool.server.safety import SafetyPolicy
    from tools.canary_desktop import enable_click_at

    class Base:
        capabilities = {"click_at": False}

        def act(self, surface, action, node_id=None):
            return ("base", action.get("op"))

    class Adapter(Base):
        def act(self, surface, action, node_id=None):
            if action.get("op") == "click_at":
                raise AssertionError("scoped read-only check must not intercept coordinate input")
            return ("scoped", action.get("op"))

    adapter = Adapter()
    adapter.safety_policy = SafetyPolicy.default()
    policy = enable_click_at(adapter, adapter.safety_policy)
    assert policy.allow_desktop_click_at is True
    assert adapter.safety_policy is policy
    assert adapter.capabilities["click_at"] is True
    assert adapter.act("surface", {"op": "click_at"}) == ("base", "click_at")
    assert adapter.act("surface", {"op": "click"}) == ("scoped", "click")


def test_screenshot_baseline_mixed_image_result_has_no_structured_output_schema():
    import ast
    import asyncio
    import inspect
    from mcp.server.fastmcp import FastMCP, Image

    from tools import canary_vision_mcp

    source = ast.parse(inspect.getsource(canary_vision_mcp))
    screenshot_defs = [node for node in ast.walk(source) if isinstance(node, ast.FunctionDef) and node.name == "screenshot"]
    assert screenshot_defs and all(node.returns is None for node in screenshot_defs)

    mcp = FastMCP("test")

    def screenshot() -> str:
        return ["{}", Image(data=b"\x89PNG", format="png")]

    mcp.add_tool(screenshot, name="screenshot", description="test", structured_output=False)

    async def call():
        return await mcp._tool_manager.call_tool("screenshot", {}, context=None, convert_result=True)

    blocks = asyncio.run(call())
    assert {block.type for block in blocks} == {"text", "image"}


def test_visual_fallback_recorder_returns_image_content_without_private_tool_patching(tmp_path):
    import struct
    from mcp.server.fastmcp import Image
    from tools.canary_desktop import VisualBenchRecorder

    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 2, 3) + b"\x00" * 16
    capture = tmp_path / "capture.png"
    capture.write_bytes(png)
    payload = {"data": {"mime_type": "image/png", "path": str(capture), "coordinate_frame": {"viewport": [2, 3], "image_size": [2, 3]}}}

    class Core:
        adapters = {}

    recorder = VisualBenchRecorder(Core(), log_path=tmp_path / "server.jsonl", task_id="task", goal="", check={})

    def operation():
        return json.dumps(payload)

    result = recorder.invoke("screenshot", operation, {"surface": "s0"})
    assert len(result) == 2 and isinstance(result[1], Image) and result[1].data == png
    assert str(capture) not in result[0] and "image_base64" not in result[0]
    logged = [json.loads(line) for line in (tmp_path / "server.jsonl").read_text().splitlines()]
    assert logged[0]["image_bytes"] == len(png)
    assert (logged[0]["width"], logged[0]["height"]) == (2, 3)

    import inspect
    import tools.canary_desktop as desktop_module
    assert "_tool_manager" not in inspect.getsource(desktop_module.serve_native)
    assert "make_visual_screenshot_tool" not in inspect.getsource(desktop_module)


def test_invalid_attempts_are_harness_or_isolation_for_non_devin_agents():
    task = Task("task", "web", "fake", "fake")

    @contextmanager
    def setup(_):
        yield Prepared("prompt", lambda _: False, lambda: Attempt(), "fake")

    bad = run_task(task, setup, lambda *_: Attempt(valid=False, failure_class="harness or isolation"), "tiny-grounder")
    assert bad["status"] == "invalid"
    assert bad["failure_class"] == "harness or isolation"
    assert bad["failure_class_source"] == "deterministic"


def test_plain_and_visual_native_arm_capability_boundaries(tmp_path):
    from tools.canary_desktop import native_adapter_and_policy

    if sys.platform != "darwin":
        pytest.skip("native capability construction is platform-specific")
    target = Target("GrounderFixture", "GrounderFixture Icons", pid=123)
    plain, _ = native_adapter_and_policy((target,), tmp_path / "axdump", False)
    assert plain.capabilities["screenshot"] is False
    assert plain.capabilities["ocr"] is False
    assert plain.capabilities["click_at"] is False
    visual, policy = native_adapter_and_policy((target,), tmp_path / "axdump", True)
    assert policy.allow_desktop_click_at is True
    assert visual.capabilities["click_at"] is True


def test_enable_click_at_still_enforces_read_only_targets():
    from grounder_tool.server.safety import SafetyPolicy
    from tools.canary_desktop import enable_click_at

    class Base:
        capabilities = {"click_at": False}

        def act(self, surface, action, node_id=None):
            return "base"

    class Adapter(Base):
        def act(self, surface, action, node_id=None):
            return "scoped"

    adapter = Adapter()
    adapter.safety_policy = SafetyPolicy.default()
    adapter.targets = {"surface": Target("App", "Window", read_only=True)}
    enable_click_at(adapter, adapter.safety_policy)
    with pytest.raises(Exception, match="read-only"):
        adapter.act("surface", {"op": "click_at"})


@pytest.fixture
def html_page():
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        yield page
        browser.close()


def test_gitlab_html_fixture_scrapers_exclude_navbar_and_note_links(html_page):
    from tools.canary_web import gitlab_issue_titles, gitlab_project_link

    html_page.set_content('''
      <nav><a href="/explore">Explore</a><a href="/group/in-navbar">Navbar</a></nav>
      <main><ul class="projects-list"><li><a href="/group/demo">Demo Project</a></li></ul>
      <div class="issues-list">
        <a href="/group/demo/-/issues/1">First issue</a>
        <a href="/group/demo/-/issues/1#notes">1 note</a>
        <a href="/group/demo/-/issues/2">Second issue</a>
      </div></main>
    ''')
    assert gitlab_project_link(html_page) == ("group/demo", "Demo Project")
    assert gitlab_issue_titles(html_page) == ["First issue", "Second issue"]


def test_reddit_html_fixture_scrapers_scope_rows_and_comment_prefixes(html_page):
    from tools.canary_web import comment_rows, reddit_forum_links, submission_rows

    html_page.set_content('''
      <nav><a href="/f/all">All</a></nav>
      <main><table><tr><td><a href="/f/python">Python</a></td></tr></table>
      <div class="submission-list"><div class="submission-row">
        <div class="submission-title"><a class="submission-link" href="https://external.example/article">A post</a></div>
        <a class="submission-comments" href="/f/python/1/post">1 comment</a>
        <a class="submission-user" href="/user/alice">alice</a>
      </div></div>
      <section class="comments"><div class="comment">
        <span class="comment-user">bob</span><div class="comment-body">  hello\n    world  </div>
      </div><div class="comment"><span class="comment-user">c</span><div class="comment-body">two</div></div>
      <div class="comment"><span class="comment-user">d</span><div class="comment-body">three</div></div>
      <div class="comment"><span class="comment-user">e</span><div class="comment-body">four</div></div>
      </section></main>
    ''')
    assert reddit_forum_links(html_page) == ["python"]
    assert submission_rows(html_page) == [{"title": "A post", "author": "alice", "href": "/f/python/1/post"}]
    assert comment_rows(html_page)[:3] == [
        {"author": "bob", "body_prefix": "hello world"},
        {"author": "c", "body_prefix": "two"}, {"author": "d", "body_prefix": "three"},
    ]


def test_map_directions_parser_accepts_clock_hours_and_minutes():
    from tools.canary_web import parse_directions_text

    assert parse_directions_text("Distance 2.5 km Time 0:12") == {
        "distance_value": 2.5, "distance_unit": "km", "duration_minutes": 12.0,
    }
    assert parse_directions_text("1 hour 5 minutes, 900 m") == {
        "distance_value": 900.0, "distance_unit": "m", "duration_minutes": 65.0,
    }
    assert parse_directions_text("No route text") is None


def test_label_oracle_injects_only_unnamed_fixture_buttons_by_bounds_identity():
    from grounder.records import Element, Page
    from tools.canary_desktop import FIXTURE_ICON_LABELS, FIXTURE_ICON_VISUAL_ORDER, inject_fixture_icon_labels

    elements = []
    # Deliberately reverse construction order; injection must use bounds order, not extraction order.
    for index, key in reversed(list(enumerate(FIXTURE_ICON_VISUAL_ORDER))):
        elements.append(Element(
            id=index, role="button", text="", tag="AXButton", abs_box=[100 + index * 40, 10, 30, 30],
            node_id=f"node-{index}", source="ax",
        ))
    absent_region = Element(id=99, role="other", text="", tag="AXGroup", abs_box=[10, 100, 100, 50], node_id="canvas", source="ax")
    window_chrome = Element(id=98, role="button", text="", tag="AXButton", abs_box=[8, 4, 12, 12], node_id="close", source="ax")
    elements.extend([absent_region, window_chrome])
    page = Page(page_id="p", url="ax:", site="ax", title="GrounderFixture Icons", viewport=[500, 180], doc_size=[500, 180], elements=elements)
    injected = inject_fixture_icon_labels(page)
    assert set(injected) == {f"node-{index}" for index in range(6)}
    ordered = sorted((element for element in elements if element.tag == "AXButton" and element.abs_box[2] >= 20), key=lambda item: item.abs_box[0])
    assert [element.text for element in ordered] == [FIXTURE_ICON_LABELS[key] for key in FIXTURE_ICON_VISUAL_ORDER]
    assert absent_region.text == "" and window_chrome.text == ""
    assert all(meta["original_text"] == "" and len(meta["bounds"]) == 4 for meta in injected.values())


def test_ax_gap_audit_counts_unnamed_after_pick_text_fallbacks():
    from tools.ax_gap_audit import audit_payload

    payload = {"elements": [
        {"tag": "AXButton", "title": "", "help": "Share document"},
        {"tag": "AXButton", "title": "", "help": ""},
        {"tag": "AXTextField", "text": "editable"},
    ]}
    row = audit_payload("App", payload, [{"label": "Share document"}, {"label": "Missing visible control"}])
    assert (row.interactive_controls, row.unnamed_controls) == (2, 1)
    assert (row.expected_probes, row.absent_probes) == (2, 1)


class _FakeImage:
    def __init__(self, data, format):
        self.data = data
        self.format = format
        self.type = "image"


class _FakeRecorder:
    def __init__(self):
        self.logged = []

    def invoke(self, name, operation, args):
        result = operation()
        self.logged.append((name, result, args))
        return result


class _FakeElement:
    focused = True
    role = "textbox"
    tag = "AXTextArea"
    node_id = "node-1"


class _FakePage:
    elements = [_FakeElement()]


class _FakeVisionAdapter:
    def __init__(self, read_only=False):
        self.targets = {"s0": Target("App", "Window", pid=1, read_only=read_only)}
        self.actions = []

    def snapshot(self, surface):
        assert surface == "s0"
        return _FakePage()


class _FakeState:
    revision = 3


class _FakeVisionCore:
    def __init__(self, png_path=None):
        self.states = {"s0": _FakeState()}
        self.png_path = png_path

    def act(self, action):
        return {"surface": action["surface"], "revision": 4, "data": {"secret_ax_receipt": "hidden", "node": "hidden"}}

    def screenshot(self, surface, ref, inline):
        assert inline is False
        return {"data": {"path": str(self.png_path), "coordinate_frame": {"viewport": [2, 2], "image_size": [2, 2]}}}

    def done(self, result):
        return {"done": result}


def _vision_tools(tmp_path, monkeypatch, read_only=False):
    from tools import canary_vision_mcp

    adapter = _FakeVisionAdapter(read_only)
    calls = []

    def fake_ax_act(adapter_arg, surface, action, node_id=None):
        calls.append((surface, dict(action), node_id))
        return {"ok": True}

    monkeypatch.setattr(canary_vision_mcp.AXAdapter, "act", fake_ax_act)
    png = tmp_path / "shot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
    core = _FakeVisionCore(png)
    recorder = _FakeRecorder()
    tools = canary_vision_mcp.make_screenshot_only_tools(adapter, core, recorder, _FakeImage)
    return tools, recorder, calls


def test_scoped_uia_surface_keys_and_read_only_click_at_guard(monkeypatch):
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.safety import SafetyPolicy
    from grounder_tool.server.uia import UIAutomationAdapter
    from tools.canary_desktop import ScopedUIA, enable_click_at

    monkeypatch.setattr(UIAutomationAdapter, "__init__", lambda self: None)
    adapter = ScopedUIA((Target("Settings", "Settings", handle=123, read_only=True),))
    assert set(adapter.targets) == {"uia-123"}
    assert adapter.handles == {123}
    enable_click_at(adapter, SafetyPolicy.default())
    with pytest.raises(AdapterError, match="read-only"):
        adapter.act("uia-123", {"op": "click_at", "x": 1, "y": 2})
    with pytest.raises(AdapterError):
        adapter.open_target("surface", "123")


def test_screenshot_only_click_at_has_no_ax_receipt_leak(tmp_path, monkeypatch):
    tools, _recorder, _calls = _vision_tools(tmp_path, monkeypatch)
    payload = json.loads(tools["click_at"](10, 20, "s0", 3))
    assert payload == {"surface": "s0", "revision": 4, "clicked": True}
    assert "secret_ax_receipt" not in json.dumps(payload) and "node" not in payload


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises the macOS AX baseline")
def test_screenshot_only_screenshot_reports_surfaces_without_path(tmp_path, monkeypatch):
    tools, recorder, _calls = _vision_tools(tmp_path, monkeypatch)
    text, image = tools["screenshot"]("s0")
    payload = json.loads(text)
    assert payload["data"]["surfaces"] == [{"surface": "s0", "title": "Window"}]
    assert "path" not in payload["data"] and "image_base64" not in payload["data"]
    assert image.format == "png"
    assert "image_base64" in recorder.logged[-1][1]


def test_screenshot_only_key_enforces_revision_and_returns_post_action_revision(tmp_path, monkeypatch):
    tools, _recorder, _calls = _vision_tools(tmp_path, monkeypatch)
    payload = json.loads(tools["key"]("ctrl+s", "s0", 3))
    assert payload == {"surface": "s0", "revision": 4, "keyed": True}
    with pytest.raises(ValueError, match="current revision"):
        tools["key"]("ctrl+s", "s0", 2)


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises the macOS AX baseline")
def test_screenshot_only_type_text_enforces_revision_read_only_and_ax_path(tmp_path, monkeypatch):
    tools, _recorder, calls = _vision_tools(tmp_path, monkeypatch)
    payload = json.loads(tools["type_text"]("a\r\nb", "s0", 3, press_enter=True))
    assert payload["typed_characters"] == 4
    assert calls[0][1] == {"op": "focus"}
    assert calls[1][1] == {"op": "type", "text": "a\nb\n", "replace": False}
    assert calls[1][2] == "node-1"
    with pytest.raises(ValueError, match="current revision"):
        tools["type_text"]("x", "s0", 2)

    read_only_tools, _recorder, _calls = _vision_tools(tmp_path, monkeypatch, read_only=True)
    with pytest.raises(ValueError, match="read-only"):
        read_only_tools["type_text"]("x", "s0", 3)


def test_screenshot_only_serve_registers_only_minimal_tools_with_fake_adapter(tmp_path, monkeypatch):
    if sys.platform != "darwin":
        pytest.skip("macOS fake adapter path")
    import mcp.server.fastmcp as fastmcp_module
    import grounder_tool.server.core as core_module
    from tools import canary_vision_mcp

    class FakeAdapter:
        capabilities = {"click_at": False}
        targets = {"s0": Target("App", "Window", pid=1)}

        def __init__(self, targets, binary):
            pass

        def screenshot(self, surface, node_id=None):
            return b"png", {"viewport": [1, 1], "image_size": [1, 1]}

    class FakeCore:
        def __init__(self, adapter, **kwargs):
            self.adapter = adapter
            self.adapters = {"main": adapter}
            self.states = {}

        def close(self):
            pass

    class FakeMCP:
        instances = []

        def __init__(self, name, instructions=""):
            self.name = name
            self.instructions = instructions
            self.tools = {}
            FakeMCP.instances.append(self)

        def add_tool(self, fn, name, description):
            self.tools[name] = fn

        def run(self, transport):
            assert transport == "stdio"

    monkeypatch.setattr(canary_vision_mcp, "ScopedAX", FakeAdapter)
    monkeypatch.setattr(canary_vision_mcp, "enable_click_at", lambda adapter, policy: policy)
    monkeypatch.setattr(canary_vision_mcp, "GrounderCore", FakeCore)
    monkeypatch.setattr(fastmcp_module, "FastMCP", FakeMCP)
    canary_vision_mcp.serve((Target("App", "Window", pid=1),), tmp_path / "log.jsonl", "task", 5, tmp_path / "axdump")
    mcp = FakeMCP.instances[-1]
    assert set(mcp.tools) == {"screenshot", "focus", "click_at", "key", "type_text", "done"}
    assert "snapshot" not in mcp.tools and "ocr" not in mcp.tools and "find" not in mcp.tools
    assert "click_at(x, y, surface, revision)" in mcp.instructions


def test_serve_native_plain_arm_registers_no_visual_tools_with_fake_adapter(tmp_path, monkeypatch):
    if sys.platform != "darwin":
        pytest.skip("macOS fake adapter path")
    import grounder_tool.server.core as core_module
    import grounder_tool.server.mcp_app as mcp_app_module
    from tools import canary_desktop

    class PlatformBase:
        def act(self, surface, action, node_id=None):
            return {"ok": True}

    class FakeAdapter(PlatformBase):
        capabilities = {"screenshot": True, "ocr": True, "click_at": True}

        def __init__(self, targets, binary):
            self.targets = {"s0": targets[0]}

        def act(self, surface, action, node_id=None):
            return {"ok": True}

        def screenshot(self, surface, node_id=None):
            return b"png", {"viewport": [1, 1], "image_size": [1, 1]}

    class FakeCore:
        def __init__(self, adapter, **kwargs):
            self.adapter = adapter
            self.adapters = {"main": adapter}
            self.states = {}

        def close(self):
            pass

    class FakeToolManager:
        def get_tool(self, name):
            return None

    class FakeMCP:
        def __init__(self):
            self._tool_manager = FakeToolManager()

        def run(self, transport):
            assert transport == "stdio"

    class FakeResult:
        def result(self, timeout):
            return None

    class FakePool:
        def submit(self, fn, *args):
            fn(*args)
            return FakeResult()

        def shutdown(self):
            pass

    seen = {}

    def fake_build(core, recorder, profile):
        seen["capabilities"] = dict(core.adapter.capabilities)
        return FakeMCP(), FakePool()

    monkeypatch.setattr(canary_desktop, "ScopedAX", FakeAdapter)
    monkeypatch.setattr(core_module, "GrounderCore", FakeCore)
    monkeypatch.setattr(mcp_app_module, "build_mcp", fake_build)
    canary_desktop.serve_native(
        (Target("App", "Window", pid=1),), tmp_path / "log.jsonl", "task", 5, tmp_path / "axdump",
        visual_fallback=False,
    )
    assert seen["capabilities"] == {"screenshot": False, "ocr": False, "click_at": False}

    recorders = []

    def fake_visual_build(core, recorder, profile):
        recorders.append(recorder)
        return FakeMCP(), FakePool()



    monkeypatch.setattr(canary_desktop, "ScopedAX", FakeAdapter)
    monkeypatch.setattr(mcp_app_module, "build_mcp", fake_visual_build)
    canary_desktop.serve_native(
        (Target("App", "Window", pid=1),), tmp_path / "visual-log.jsonl", "task", 5, tmp_path / "axdump",
        visual_fallback=True,
    )
    assert isinstance(recorders[-1], canary_desktop.VisualBenchRecorder)
    assert not hasattr(FakeMCP, "patched")
