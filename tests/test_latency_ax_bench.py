"""Unit tests for the latency benchmark's pure parts: argument building and the fail-closed lock check."""

import plistlib
from pathlib import Path

from tools.latency_ax_bench import PhaseRecorder, build_act_args, build_dump_args, console_locked, measure_e2e


def ioreg_plist(locked: bool | None) -> bytes:
    entry = {} if locked is None else {"IOConsoleLocked": locked}
    return plistlib.dumps([entry])


def test_console_locked_fails_closed_on_garbage():
    assert console_locked(b"not a plist") is True
    assert console_locked(b"") is True


def test_console_locked_reads_the_key():
    assert console_locked(ioreg_plist(True)) is True
    assert console_locked(ioreg_plist(False)) is False
    # A missing key is uncertainty, and uncertainty fails closed.
    assert console_locked(ioreg_plist(None)) is True


def test_console_locked_reads_real_ioreg_dict_shape():
    # `ioreg -n Root -d1 -a` emits a single root dict, not a list.
    assert console_locked(plistlib.dumps({"IOConsoleLocked": False})) is False
    assert console_locked(plistlib.dumps({"IOConsoleLocked": True})) is True
    assert console_locked(plistlib.dumps({})) is True


def test_build_act_args_carries_full_identity_validation():
    args = build_act_args(
        42, "press", "ax3",
        {"tag": "AXCheckBox", "label": "Enable fixture mode", "bounds": [10.0, 20.0, 100.0, 24.0]},
        "walk-token",
    )
    assert args[:4] == ["--pid", "42", "--act", "press"]
    assert "--node" in args and args[args.index("--node") + 1] == "ax3"
    assert args[args.index("--expected-tag") + 1] == "AXCheckBox"
    assert args[args.index("--expected-label") + 1] == "Enable fixture mode"
    assert args[args.index("--expected-bounds") + 1] == "10.0,20.0,100.0,24.0"
    assert args[args.index("--cache-walk") + 1] == "walk-token"


def test_build_act_args_without_cache_walk_omits_the_flag():
    args = build_act_args(42, "press", "ax3", {"tag": "AXCheckBox", "label": "x", "bounds": [1, 2, 3, 4]})
    assert "--cache-walk" not in args
    # Both arms still get identical validation arguments.
    assert "--expected-bounds" in args and "--expected-label" in args


def test_build_act_args_skips_malformed_bounds():
    args = build_act_args(42, "press", "ax3", {"tag": "AXCheckBox", "label": "x", "bounds": [1, 2]})
    assert "--expected-bounds" not in args


def test_build_dump_args():
    assert build_dump_args(42) == ["--pid", "42"]


FIXTURES = Path(__file__).parent / "fixtures" / "ax"


def _fixture_page():
    """Minimal fixture-like dump: the fixture checkbox the bench targets plus a second control."""
    from grounder.extract.ax import page_from_dump

    def element(index, text, tag, role):
        return {
            "id": index, "role": role, "text": text, "tag": tag, "context": "GrounderFixture",
            "box": [0.1, 0.1 + index * 0.05, 0.5, 0.04], "abs_box": [80.0, 60.0 + index * 30, 400.0, 24.0],
            "in_viewport": True, "enabled": True, "conf": 1.0, "source": "ax", "href": "",
            "visible_text": text, "nonvisual_text": "",
        }

    raw = {
        "viewport": [800, 600], "doc_size": [800, 600], "title": "GrounderFixture",
        "app": "GrounderFixture", "origin": [0, 0],
        "elements": [
            element(0, "Enable fixture mode", "AXCheckBox", "checkbox"),
            element(1, "Fixture text", "AXTextField", "textfield"),
        ],
        "collections": [],
    }
    return page_from_dump(raw, "ax-bench-fixture", "fixture")


def _real_core(cache_hit=True):
    """Real AXAdapter + GrounderCore with only the process boundary injected — exactly how the
    server tests build their fast-path fixtures, so any API drift in measure_e2e fails here."""
    from grounder_tool.server.ax import AXAdapter
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.refs import commit_page

    page = _fixture_page()

    def fake_dump(**kwargs):
        return page

    def fake_action(**kwargs):
        return {"ok": True, "method": "AXPress", "window_changed": False, "cache_hit": cache_hit}

    adapter = AXAdapter(opener=lambda app: None, dumper=fake_dump, action_runner=fake_action, open_timeout=0.1)
    surface = adapter.register_process(4242, "GrounderFixture", "GrounderFixture")
    adapter.snapshot(surface)
    core = GrounderCore(adapter)
    core._sync_surfaces()
    state = core.states[surface]
    commit_page(state, adapter._last_pages[surface])
    return core, adapter, surface


def test_phase_recorder_restores_callables_and_records_cache_hit():
    core, adapter, surface = _real_core()
    original_dump = adapter.dumper
    original_action = adapter._run_action
    with PhaseRecorder(adapter) as recorder:
        assert adapter.dumper is not original_dump
    assert adapter.dumper is original_dump
    # _run_action is a class-level method: a correct restore unshadows the instance attribute.
    assert "_run_action" not in adapter.__dict__
    assert adapter._run_action.__func__ is type(adapter)._run_action
    core.close()
    adapter.close()


def test_phase_recorder_phase_split():
    core, adapter, surface = _real_core()
    with PhaseRecorder(adapter) as recorder:
        adapter.dumper(app="GrounderFixture")
        adapter._run_action("GrounderFixture", {"op": "press"}, None, None)
        adapter.dumper(app="GrounderFixture")
    kinds = [e[0] for e in recorder.events]
    assert kinds == ["extract", "dispatch", "extract"]
    core.close()
    adapter.close()


def test_measure_e2e_fast_path_and_cache_hits(monkeypatch):
    """measure_e2e drives the real GrounderCore/AXAdapter API end to end: register_process binds the
    pid, refs refresh from snapshot envelopes, cache hits surface in the timed dispatch."""
    from grounder_tool.server.ax import AXAdapter
    from grounder_tool.server.core import GrounderCore

    real_adapter_init = AXAdapter.__init__
    built = {}

    def fake_action(**kwargs):
        return {"ok": True, "method": "AXPress", "window_changed": False, "cache_hit": True}

    def patched_init(self, *args, **kwargs):
        # Inject the process-boundary stubs into the real adapter the bench constructs.
        kwargs["opener"] = lambda app: None
        kwargs["dumper"] = lambda **kw: _fixture_page()
        kwargs["action_runner"] = fake_action
        kwargs["open_timeout"] = 0.1
        real_adapter_init(self, *args, **kwargs)
        built["adapter"] = self

    monkeypatch.setattr(AXAdapter, "__init__", patched_init)
    result = measure_e2e(Path(__file__), pid=4242, samples=2)
    assert "error" not in result, result.get("error")
    assert result["cache_hit_rate"] == 1.0
    assert result["fast_path_seen"] is True
    assert "single_act_wall" in result and "batch_5_wall" in result
    assert "single_act" in result and "batch_5" in result
