import json
from contextlib import contextmanager

import pytest

from tools import canary
from tools.canary import Attempt, Prepared, Target, Task, run_task, summarize
from tools.canary_web import ACTIVE_IDS, load_configs, response_matches, route_matches, terminal_prompts


def test_task_registry_has_expanded_surface_slices():
    specs = canary.task_set()
    assert len({task.id for task in specs}) == len(specs) == 25
    assert sum(task.surface == "web" and task.status != "pending" for task in specs) == 10
    assert sum(task.surface == "macos" and task.status != "pending" for task in specs) == 10
    assert sum(task.surface == "windows" and task.status != "pending" for task in specs) == 5
    assert sum(task.status == "pending" for task in specs) == 0
    assert all(task.status == "not-live-verified" for task in specs if task.surface == "windows")
    assert len(ACTIVE_IDS) == 5
    ax_gap = {task.id for task in specs if task.ax_gap_slice}
    assert ax_gap == {
        "mac-finder-icon-view", "mac-finder-gallery-view", "mac-preview-markup",
        "mac-safari-bookmarks-sidebar", "mac-vscode-search-panel",
    }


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
        "--task", "mac-fixture", "--agent", "codex:fake", "--arm-seed", "42",
        "--arm", "tiny-grounder", "--arm", "screenshot-only",
    ])
    assert code == 0
    expected = canary.shuffled_arm_order(42, "codex:fake", "mac-fixture", ("tiny-grounder", "screenshot-only"))
    assert calls == [("mac-fixture", arm) for arm in expected]
    rows = [json.loads(line) for line in next(tmp_path.rglob("results.jsonl")).read_text().splitlines()]
    task_rows = [row for row in rows if row["type"] == "task"]
    assert [row["arm"] for row in task_rows] == expected
    assert all(row["arm_order"] == expected and row["arm_order_seed"] == 42 for row in task_rows)
    assert [row["arm_order_index"] for row in task_rows] == [0, 1]
    assert {row["arm"] for row in rows if row["type"] == "summary"} == set(expected)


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
    assert totals["failure_classes"]["bad budget compression"] == 1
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
            "verified_success": True, "input_tokens": 10, "wall_seconds": 1.0, "failure_class": None,
            "screenshot_calls": 2, "screenshot_image_bytes": 1000, "screenshot_tokens_est": 300,
        },
        {
            "verified_success": False, "input_tokens": 20, "wall_seconds": 2.0,
            "failure_class": "missing structure (absent from AX)",
            "screenshot_calls": 1, "screenshot_image_bytes": 2000, "screenshot_tokens_est": 500,
        },
    ]
    summary = summarize(rows, "screenshot-only")
    assert summary["screenshot_calls"] == 3
    assert summary["screenshot_image_bytes"] == 3000
    assert summary["screenshot_tokens_est"] == 800
    assert summary["failure_classes"]["missing structure (absent from AX)"] == 1
    assert "unnamed control" in summary["failure_classes"]


def test_custom_web_matcher_reads_result_answer_shape():
    from tools.canary_web import custom_envelope, custom_response_matches

    expected = custom_envelope({"project": "group/demo", "issue_titles": ["One", "Two"]})
    attempt = Attempt(answer=dict(expected), done=True)
    assert custom_response_matches(attempt, expected)
    assert custom_response_matches(Attempt(answer=json.dumps(expected), done=True), expected)
    assert not custom_response_matches(Attempt(answer={**expected, "retrieved_data": None}, done=True), expected)


def test_mac_type_script_scopes_to_pid_and_escapes_literal_text():
    from tools.canary_vision_mcp import mac_type_script

    script = mac_type_script(123, 'a"b\\c\n\t')
    assert 'unix id is 123' in script
    assert 'keystroke "a\\"b\\\\c"' in script
    assert 'key code 36' in script and 'key code 48' in script


def test_windows_type_sequence_escapes_sendkeys_control_characters():
    from tools.canary_vision_mcp import windows_type_sequence

    assert windows_type_sequence("a+z%^~(){}\n") == "a{+}z{%}{^}{~}{(}{)}{{}{}}\n"


@pytest.mark.parametrize("arm,module,visual_flag", [
    ("tiny-grounder-visual", "tools.canary", True),
    ("screenshot-only", "tools.canary_vision_mcp", False),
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
    if arm == "screenshot-only":
        assert "no accessibility tree" in prompt
        assert "click_xy" not in prompt
    else:
        assert "visual fallback" in prompt


def test_visual_fallback_shrinks_oversized_window_png_and_preserves_logical_viewport():
    pytest.importorskip("PIL")
    from io import BytesIO

    from PIL import Image
    from tools.canary_desktop import shrink_png_for_inline

    image = Image.new("RGB", (2400, 1600), "white")
    out = BytesIO()
    image.save(out, format="PNG")
    frame = {"viewport": [1200, 800], "image_size": [2400, 1600], "scope": "window"}
    png, shrunk = shrink_png_for_inline(out.getvalue(), frame, target_bytes=1)
    assert len(png) <= len(out.getvalue())
    assert shrunk["viewport"] == [1200, 800]
    assert shrunk["image_size"][0] < 2400
    assert shrunk["scope"] == "window"


def test_visual_fallback_enables_click_at_in_adapter_policy_not_only_core():
    from grounder_tool.server.safety import SafetyPolicy
    from tools.canary_desktop import enable_click_at

    class Adapter:
        capabilities = {"click_at": False}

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

    def screenshot():
        return ["{}", Image(data=b"\x89PNG", format="png")]

    mcp.add_tool(screenshot, name="screenshot", description="test")

    async def call():
        return await mcp._tool_manager.call_tool("screenshot", {}, context=None, convert_result=True)

    blocks = asyncio.run(call())
    assert {block.type for block in blocks} == {"text", "image"}


def test_visual_fallback_screenshot_returns_image_content_while_logging_base64():
    import base64
    from mcp.server.fastmcp import Image
    from mcp.server.fastmcp.tools.base import Tool
    from tools.canary_desktop import make_visual_screenshot_tool

    png = b"\x89PNG\r\n"
    payload = {"data": {"image_base64": base64.b64encode(png).decode(), "path": "/private/capture.png"}}

    class Core:
        def screenshot(self, surface, ref, inline):
            assert inline is True
            return payload

    class Recorder:
        def __init__(self):
            self.logged = ""

        def invoke(self, name, operation, args):
            assert name == "screenshot"
            self.logged = operation()
            return self.logged

    recorder = Recorder()
    fn = make_visual_screenshot_tool(Core(), recorder, Image)
    result = fn("surface")
    assert len(result) == 2 and result[1].data == png
    assert "image_base64" not in result[0] and "/private/capture.png" not in result[0]
    assert "image_base64" in recorder.logged
    assert Tool.from_function(fn, name="screenshot").output_schema is None
