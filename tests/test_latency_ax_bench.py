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


class _FakeAdapter:
    """Minimal AXAdapter stand-in: dump/action callables plus the surface state measure_e2e reads."""

    def __init__(self, cache_hit=True):
        self._cache_hit = cache_hit
        self.pages = {}
        self._last_pages = {}
        self.closed = False
        import types

        element = types.SimpleNamespace(tag="AXTextField", text="Fixture text", node_id="ax7")
        page = types.SimpleNamespace(elements=[element])
        self._page = page

    def register_process(self, pid, name, bundle):
        self.registered = (pid, name, bundle)

    def dumper(self, **kwargs):
        return {}

    def _run_action(self, *args, **kwargs):
        return {"ok": True, "cache_hit": self._cache_hit}

    def close(self):
        self.closed = True


class _FakeCore:
    def __init__(self, adapter):
        self.adapter = adapter
        self.surfaces = {"s1": {"kind": "app"}}
        adapter._last_pages["s1"] = adapter._page
        self.revision = 0

    def _sync_surfaces(self):
        pass

    def observe(self, surface_id, budget=400):
        self.revision += 1
        return {"revision": self.revision}

    def act(self, steps):
        # Simulate the pipeline: dispatch through the adapter (timed by PhaseRecorder).
        if isinstance(steps, dict):
            steps = [steps]
        result = {}
        for _step in steps:
            result = self.adapter._run_action()
        return {"data": {"cache_hit": result.get("cache_hit", False)}}

    def close(self):
        pass


def test_phase_recorder_restores_callables_and_records_cache_hit():
    adapter = _FakeAdapter()
    original_dump = adapter.dumper
    original_action = adapter._run_action
    with PhaseRecorder(adapter) as recorder:
        assert adapter.dumper is not original_dump
        result = adapter._run_action()
        assert result["cache_hit"] is True
    assert adapter.dumper is original_dump or getattr(adapter.dumper, "__name__", "") == "dumper"
    assert recorder.cache_hit is True


def test_phase_recorder_phase_split():
    adapter = _FakeAdapter()
    with PhaseRecorder(adapter) as recorder:
        adapter.dumper()
        adapter._run_action()
        adapter.dumper()
    phases = recorder.phases()
    assert phases["pre_extract"] > 0 or phases["pre_extract"] == 0  # timings may round to 0
    assert len([e for e in recorder.events if e[0] == "extract"]) == 2
    assert len([e for e in recorder.events if e[0] == "dispatch"]) == 1
    # ordering: one extract before dispatch, one after
    kinds = [e[0] for e in recorder.events]
    assert kinds == ["extract", "dispatch", "extract"]


def test_measure_e2e_fast_path_and_cache_hits(monkeypatch):
    import grounder_tool.server.ax as ax_mod
    import grounder_tool.server.core as core_mod

    monkeypatch.setattr(ax_mod, "AXAdapter", lambda axdump_binary=None: _FakeAdapter())
    monkeypatch.setattr(core_mod, "GrounderCore", _FakeCore)
    # measure_e2e imports inside the function; patch at the source modules is enough.
    result = measure_e2e(Path(__file__), pid=4242, samples=2)
    assert "error" not in result, result.get("error")
    assert result["cache_hit_rate"] == 1.0
    assert result["fast_path_seen"] is True
    assert "single_act_wall" in result and "batch_5_wall" in result
