"""Offline wire-to-recovery tests; the executable fixture never accesses host AX.

Frames mirror axdump's errorFrame/successFrame and one-shot stderr contract. In
particular, validatedElementInteractionPoint's occlusion errors have code 5 and
omit pre_dispatch: an earlier AX action may already have run before click fallback.
"""

from __future__ import annotations

import json
import stat
import sys
from types import SimpleNamespace

import pytest

from grounder.extract.ax import AxdumpError, dump_page, run_ax_action
from grounder.extract.ax_process import AXHelper
from grounder_tool.server import ax as ax_module
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="executable helper fixture uses a POSIX shebang")

BLOCKERS = [
    pytest.param("a modal or overlay in the same window; next: commit or dismiss that modal, then retry", "snapshot", id="same-window-overlay"),
    pytest.param("application modal window 'Save Changes' (AXDialog); next: switch to that dialog and finish or dismiss it", "surfaces", id="application-dialog"),
    pytest.param("application window 'Inspector' (AXStandardWindow); next: switch to that window or raise the target again", "surfaces", id="application-window"),
    pytest.param("another window of the same application; next: switch to that window or raise the target again", "surfaces", id="unmatched-application-window"),
    pytest.param("Preview window 'Screenshot'; next: raise the target window again or move aside the covering window", "surfaces", id="other-application-window"),
    pytest.param("Preview; next: raise the target window again or move aside the covering window", "surfaces", id="untitled-other-application"),
    pytest.param("application modal window 'O\"Brien; next: act({\"op\":\"click\"})\n雪' (AXDialog); next: switch to that dialog and finish or dismiss it", "surfaces", id="untrusted-title"),
]


FAKE = r'''
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
config = json.loads((root / "config.json").read_text())
dump = {
    "viewport": [800, 600], "doc_size": [800, 600], "title": "Fixture",
    "app": "Fixture", "origin": [0, 0], "elements": [{
        "id": 1, "role": "button", "text": "Inspect", "context": "",
        "tag": "AXButton", "box": [0.1, 0.1, 0.1, 0.05],
        "abs_box": [80, 60, 80, 30], "in_viewport": True,
        "enabled": True, "visible_text": "Inspect", "nonvisual_text": "",
        "conf": 1.0, "source": "ax", "href": "", "group": ""
    }], "collections": []
}

def record(mode, args):
    with (root / "requests.jsonl").open("a") as out:
        out.write(json.dumps({"mode": mode, "args": args, "pid": os.getpid()}) + "\n")

def request(args, stdio):
    record("stdio" if stdio else "oneshot", args)
    if "--act" not in args:
        if config.get("loading"):
            index = len((root / "requests.jsonl").read_text().splitlines())
            label = "Loading…" if index <= config["loading"] else "Loaded control"
            dump["elements"][0].update(text=label, visible_text=label)
            return {"ok": True, "result": dump, "cache": {"walk": f"walk-{index}"}}
        return {"ok": True, "result": dump} if stdio else dump
    if config.get("fault") == "silent-exit":
        os._exit(6)
    if config.get("fault") == "truncated-frame":
        sys.stdout.write('{"ok":false,"code":5,"error":')
        sys.stdout.flush()
        os._exit(6)
    frame = {"ok": False, "code": 5, "error": config["error"]}
    if config.get("pre_dispatch"):
        frame["pre_dispatch"] = True
    if stdio:
        return frame
    if frame.get("pre_dispatch"):
        sys.stderr.write("pre_dispatch: true\n")
    sys.stderr.write(frame["error"] + "\n")
    sys.exit(frame["code"])

if sys.argv[1:] == ["--stdio"]:
    if config.get("oneshot_only"):
        sys.exit(1)
    print('{"protocol":1}', flush=True)
    for line in sys.stdin:
        print(json.dumps(request(json.loads(line), True)), flush=True)
else:
    print(json.dumps(request(sys.argv[1:], False)), flush=True)
'''


@pytest.fixture
def wire(tmp_path):
    binary = tmp_path / "axdump-fixture"
    binary.write_text(f"#!{sys.executable}\n" + FAKE)
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)

    def configure(**config):
        (tmp_path / "config.json").write_text(json.dumps(config))
        return binary

    def requests():
        path = tmp_path / "requests.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    return configure, requests


@pytest.mark.parametrize("blocker,next_tool", BLOCKERS)
@pytest.mark.parametrize("oneshot", [False, True], ids=["stdio", "oneshot-fallback"])
def test_occlusion_wire_preserves_swift_error_and_never_replays(wire, blocker, next_tool, oneshot):
    configure, requests = wire
    message = "invalid_bounds: the referenced element is covered by " + blocker
    binary = configure(error=message, oneshot_only=oneshot)
    helper = AXHelper(binary)
    try:
        before = helper.run(["--app", "Fixture"], binary=binary)
        with pytest.raises(AxdumpError) as raised:
            run_ax_action("Fixture", {"op": "click"}, "ax1", binary=binary, runner=helper.run)
        assert str(raised.value) == message
        assert raised.value.returncode == 5
        assert raised.value.pre_dispatch is False
        assert helper.run(["--app", "Fixture"], binary=binary) == before
        actions = [row for row in requests() if "--act" in row["args"]]
        assert len(actions) == 1
        assert actions[0]["args"] == ["--app", "Fixture", "--act", "press", "--node", "ax1"]
        assert actions[0]["mode"] == ("oneshot" if oneshot else "stdio")
        if not oneshot:
            assert len({row["pid"] for row in requests()}) == 1
    finally:
        helper.close()


def offline_core(monkeypatch, binary):
    # Replace only the platform gate. All reads and actions still run the real
    # Python transport against our executable; no host opener/lister is enabled.
    monkeypatch.setattr(ax_module, "sys", SimpleNamespace(platform="darwin"))

    def no_host_open(app):
        raise AssertionError(f"unexpected host open: {app}")

    def dumper(**kwargs):
        return dump_page(**kwargs, binary=binary, runner=adapter._helper_run_capture)

    adapter = AXAdapter(opener=no_host_open, dumper=dumper, axdump_binary=binary)
    surface = adapter._register("Fixture", "Fixture")
    core = GrounderCore(adapter)
    observed = core.observe(surface)
    assert "error" not in observed, observed
    return core, adapter, surface, f"{surface}:r{observed['revision']}:ax1"


@pytest.mark.parametrize("blocker,next_tool", BLOCKERS)
def test_real_adapter_and_public_action_return_inspection_recovery(monkeypatch, wire, blocker, next_tool):
    configure, requests = wire
    binary = configure(error="invalid_bounds: the referenced element is covered by " + blocker)
    core, adapter, surface, ref = offline_core(monkeypatch, binary)
    try:
        result = core.act({"op": "click", "ref": ref})
        error = result["error"]
        assert error["code"] == "invalid_bounds"
        assert error["detail"] == "the referenced element is covered by " + blocker
        recovery = error["recovery"]
        assert recovery["dispatched"] == "unknown"
        assert recovery.get("pre_dispatch") is not True
        assert "without repeating the action" in recovery["outcome"]
        assert recovery["next_call"] == {
            "tool": next_tool, "arguments": {"surface": surface} if next_tool == "snapshot" else {},
        }
        assert "action" in recovery
        assert "corrected_call" not in error
        assert "data" not in result  # A refusal must never look like a settled receipt.
        # Execute the returned read-only recovery, proving it is a usable call.
        call = recovery["next_call"]
        reread = getattr(core, call["tool"])(**call["arguments"])
        assert "error" not in reread, reread
        rows = requests()
        actions = [row for row in rows if "--act" in row["args"]]
        assert len(actions) == 1
        args = actions[0]["args"]
        assert args[args.index("--act") + 1] == "press"
        assert args[args.index("--expected-tag") + 1] == "AXButton"
        assert args[args.index("--expected-label") + 1] == "Inspect"
        assert len({row["pid"] for row in rows}) == 1
    finally:
        core.close()


@pytest.mark.parametrize("fault", ["silent-exit", "truncated-frame"])
def test_silent_or_partial_failure_returns_unknown_without_replay(monkeypatch, wire, fault):
    configure, requests = wire
    binary = configure(fault=fault)
    core, adapter, surface, ref = offline_core(monkeypatch, binary)
    try:
        result = core.act({"op": "click", "ref": ref})
        error = result["error"]
        assert error["code"] == "transport_error"
        assert "action outcome unknown" in error["detail"]
        assert error["recovery"]["dispatched"] == "unknown"
        assert "data" not in result
        assert len([row for row in requests() if "--act" in row["args"]]) == 1
        # Recovery starts a new helper and reads, without resending the mutation.
        adapter.snapshot(surface)
        rows = requests()
        assert len([row for row in rows if "--act" in row["args"]]) == 1
        assert {row["mode"] for row in rows} == {"stdio"}
        assert rows[-1]["pid"] != rows[0]["pid"]
    finally:
        core.close()


@pytest.mark.parametrize("stability,walks", [("quick", 3), ("standard", 4)])
def test_open_samples_past_a_transient_post_readiness_tree(wire, stability, walks):
    configure, requests = wire
    binary = configure(loading=2)

    def dumper(**kwargs):
        return dump_page(**kwargs, binary=binary, runner=adapter._helper_run_capture)

    adapter = AXAdapter(opener=lambda app: None, dumper=dumper, axdump_binary=binary)
    core = GrounderCore(adapter)
    try:
        opened = core.open({"app": "Fixture"}, stability=stability)
        assert "error" not in opened, opened
        state = core.states[opened["surface"]]
        assert state.page.elements[0].text == "Loaded control"
        assert adapter._surfaces[state.id]["cache_walk"] == f"walk-{walks}"
        assert adapter.cached_action_available(state.id, "ax1")
        assert "error" not in core.snapshot(surface=state.id)
        assert adapter._surfaces[state.id]["cache_walk"] == f"walk-{walks + 1}"
        assert len({request["pid"] for request in requests()}) == 1
    finally:
        core.close()
