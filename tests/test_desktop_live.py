"""Privacy-scoped live macOS AX tests.

The only application targets are the repository-owned GrounderFixture process and one Finder window on a
project scratch folder. The image test captures only the fixture window; tests skip when the console is locked.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from grounder.extract.ax import AXDUMP
from grounder.records import Element, Page, Row
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.waits import wait_until
from grounder_tool.server import compat_v1

REPO = Path(__file__).resolve().parents[1]
RUNS = REPO / "runs" / "desktop-act"
SCRATCH = RUNS / "scratch"
LATENCIES = REPO / "grounder" / "extract" / "macos" / ".build" / "live-action-latencies.json"
FIXTURE_PACKAGE = REPO / "grounder" / "extract" / "macos" / "Fixtures" / "GrounderFixture"
FIXTURE_BINARY = FIXTURE_PACKAGE / ".build" / "release" / "GrounderFixture"
FIXTURE_BUNDLE_BINARY = FIXTURE_PACKAGE / ".build" / "release" / "GrounderFixture.app" / "Contents" / "MacOS" / "GrounderFixture"
FIXTURE_INFO_PLIST = FIXTURE_PACKAGE / "Resources" / "Info.plist"
FIXTURE_APP = "GrounderFixture"
FIXTURE_TITLE = "GrounderFixture"
FIXTURE_BUILD_TIMEOUT_SECONDS = 180

pytestmark = [
    pytest.mark.desktop_live,
    pytest.mark.skipif(
        os.environ.get("TINY_GROUNDER_LIVE_DESKTOP") != "1",
        reason="live desktop tests drive the host GUI; set TINY_GROUNDER_LIVE_DESKTOP=1 to opt in",
    ),
    pytest.mark.skipif(sys.platform != "darwin", reason="live AX tests require macOS"),
    pytest.mark.skipif(not AXDUMP.exists(), reason="release axdump binary is not built"),
]


def console_locked() -> bool:
    proc = subprocess.run(["ioreg", "-n", "Root", "-d1", "-a"], check=False, capture_output=True, timeout=5)
    if proc.returncode != 0:
        return True
    try:
        return bool(plistlib.loads(proc.stdout).get("IOConsoleLocked", True))
    except Exception:
        return True


@pytest.fixture(autouse=True)
def require_unlocked_console():
    if console_locked():
        pytest.skip("macOS console is locked")


@pytest.fixture(scope="module")
def latency_report():
    data: dict[str, list[float]] = {}
    yield data
    LATENCIES.parent.mkdir(parents=True, exist_ok=True)
    LATENCIES.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture(scope="module")
def fixture_binary() -> Path:
    subprocess.run(
        ["swift", "build", "-c", "release"],
        cwd=FIXTURE_PACKAGE,
        check=True,
        timeout=FIXTURE_BUILD_TIMEOUT_SECONDS,
    )
    bundle_contents = FIXTURE_BUNDLE_BINARY.parent.parent
    FIXTURE_BUNDLE_BINARY.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_BINARY, FIXTURE_BUNDLE_BINARY)
    shutil.copy2(FIXTURE_INFO_PLIST, bundle_contents / "Info.plist")
    return FIXTURE_BUNDLE_BINARY


def successful(envelope: dict[str, Any]) -> dict[str, Any]:
    assert "error" not in envelope, envelope
    return envelope


def wait_for(condition, timeout: float = 5.0, interval: float = 0.05):
    return wait_until(condition, timeout, interval=interval)


def current_ref(surface: str, revision: int, node_id: str) -> str:
    return f"{surface}:r{revision}:{node_id}"


def act_with_revision_refresh(
    core: GrounderCore,
    latencies: dict[str, list[float]],
    adapter: AXAdapter,
    surface: str,
    build_action: Callable[[Page, int], dict[str, Any]],
    attempts: int = 4,
) -> tuple[dict[str, Any], Page]:
    """Act on a live native surface, using the contract's re-observe recovery when volatile chrome changes."""
    last_error = None
    for _ in range(attempts):
        page = wait_stable_snapshot(adapter, surface)
        observed = successful(core.observe(surface, budget=900))
        action = build_action(page, int(observed["revision"]))
        op = next(iter(action))
        start = time.perf_counter()
        envelope = compat_v1.act_action(core, surface, int(observed["revision"]), action)
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        if "error" not in envelope:
            latencies.setdefault(op, []).append(elapsed)
            return envelope, page
        last_error = envelope
        if envelope["error"]["code"] != "stale_revision":
            break
    raise AssertionError(f"action did not succeed after fresh-revision retries: {last_error}")


def snapshot_if(adapter: AXAdapter, surface: str, predicate) -> Page | None:
    try:
        page = adapter.snapshot(surface)
    except AdapterError:
        return None
    return page if predicate(page) else None


def wait_stable_snapshot(adapter: AXAdapter, surface: str, timeout: float = 5.0) -> Page:
    """Wait for two consecutive identical native snapshots; no fixed startup sleep."""
    previous: dict[str, Any] | None = None

    def stable_snapshot() -> Page | None:
        nonlocal previous
        page = adapter.snapshot(surface)
        current = page.to_dict()
        if current == previous:
            return page
        previous = current
        return None

    page = wait_until(stable_snapshot, timeout)
    if page is None:
        raise AssertionError(f"native window {surface} did not reach a stable snapshot")
    return page


def row_text(row: Row) -> str:
    return " ".join(cell.text for cell in row.cells).strip()


def element_for_row(page: Page, row: Row, *, tag: str = "AXRow") -> Element:
    element = next(
        (
            candidate
            for element_id in row.actions
            for candidate in page.elements
            if candidate.id == element_id and candidate.tag == tag and candidate.node_id
        ),
        None,
    )
    assert element is not None and element.node_id, f"row {row.key!r} has no resolvable {tag} element"
    return element


def single_element(page: Page, predicate: Callable[[Element], bool], description: str) -> Element:
    element = next((candidate for candidate in page.elements if predicate(candidate) and candidate.node_id), None)
    assert element is not None and element.node_id, f"fixture did not expose {description}"
    return element


def test_live_finder_selects_scratch_row(latency_report):
    RUNS.mkdir(parents=True, exist_ok=True)
    SCRATCH.mkdir(parents=True, exist_ok=True)
    names = ["alpha.txt", "beta.txt", "gamma.txt"]
    for name in names:
        (SCRATCH / name).write_text(f"invented {name}\n", encoding="utf-8")
    subprocess.run(["/usr/bin/open", "-a", "Finder", str(SCRATCH)], check=True, timeout=5)
    view_script = 'tell application "Finder" to set current view of first window whose name is "scratch" to list view'
    deadline = time.monotonic() + 5
    while True:
        proc = subprocess.run(["osascript", "-e", view_script], capture_output=True, timeout=2)
        if proc.returncode == 0:
            break
        if time.monotonic() >= deadline:
            proc.check_returncode()
        time.sleep(0.1)

    adapter = AXAdapter(open_timeout=4)
    core = GrounderCore(adapter)
    surface = ""
    window_closed = False
    try:
        opened = successful(compat_v1.open_target(core, {"window": "Finder::scratch"}))
        surface = opened["surface"]

        selected_node_id = ""

        def select_action(page, revision: int):
            nonlocal selected_node_id
            table = next((collection for collection in page.collections if collection.kind == "table"), None)
            assert table is not None
            row = next((item for item in table.rows if item.key.startswith("alpha.txt")), None)
            assert row is not None
            row_element = element_for_row(page, row)
            selected_node_id = row_element.node_id
            return {"select": {"ref": current_ref(surface, revision, row_element.node_id)}}

        acted, _page = act_with_revision_refresh(core, latency_report, adapter, surface, select_action)
        assert acted["data"]["readback"]["selected"] is True
        assert acted["data"]["record_diff"]["changed"] is True
        crop = adapter.crop_bounds(surface, selected_node_id)
        assert crop is not None and len(crop) == 4 and crop[2] > 0 and crop[3] > 0

        act_with_revision_refresh(core, latency_report, adapter, surface, lambda _page, _revision: {"focus": {}})
        closed, _page = act_with_revision_refresh(
            core, latency_report, adapter, surface,
            lambda _page, _revision: {"menu": {"path": ["File", "Close Window"]}},
        )
        assert closed["data"]["surface_closed"] is True
        window_closed = True
    finally:
        if surface and not window_closed:
            with suppress(Exception):
                adapter.act(surface, {"op": "focus"}, None)
                adapter.act(surface, {"op": "menu", "path": ["File", "Close Window"]}, None)
        core.close()
        for name in names:
            try:
                (SCRATCH / name).unlink()
            except FileNotFoundError:
                pass


def launch_fixture(binary: Path) -> subprocess.Popen:
    proc = subprocess.Popen([str(binary)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert proc.poll() is None, f"fixture exited during launch: {proc.stderr.read().decode(errors='replace') if proc.stderr else ''}"
    return proc


def stop_fixture(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def textbox_value(adapter: AXAdapter, surface: str) -> str:
    page = adapter.snapshot(surface)
    textbox = single_element(page, lambda element: element.tag == "AXTextField", "the fixture text field")
    return textbox.value or ""


ActionBuilder = Callable[[Page, int], dict[str, Any]]


def fixture_textbox(page: Page) -> Element:
    return single_element(page, lambda element: element.tag == "AXTextField", "the fixture text field")


def focus_textbox_action(surface: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        textbox = fixture_textbox(page)
        return {"focus": {"ref": current_ref(surface, revision, textbox.node_id)}}
    return build


def type_textbox_action(surface: str, text: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        textbox = fixture_textbox(page)
        return {"type": {"ref": current_ref(surface, revision, textbox.node_id), "text": text, "replace": True}}
    return build


def checkbox_action(surface: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        checkbox = single_element(
            page,
            lambda element: element.tag == "AXCheckBox" and "Enable fixture mode" in element.text,
            "the fixture checkbox",
        )
        return {"set_checked": {"ref": current_ref(surface, revision, checkbox.node_id), "checked": True}}
    return build


def radio_action(surface: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        radio = single_element(
            page,
            lambda element: element.tag == "AXRadioButton" and "Choice Beta" in element.text,
            "the fixture radio group",
        )
        return {"set_checked": {"ref": current_ref(surface, revision, radio.node_id), "checked": True}}
    return build


def fixture_table_row(page: Page) -> tuple[Row, Element]:
    table = next((collection for collection in page.collections if collection.kind == "table"), None)
    assert table is not None, "fixture table collection is missing"
    row = next((item for item in table.rows if "Fixture row 3" in row_text(item)), None)
    assert row is not None, "fixture table row 3 is missing"
    return row, element_for_row(page, row)


def select_table_action(surface: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        _row, element = fixture_table_row(page)
        return {"select": {"ref": current_ref(surface, revision, element.node_id)}}
    return build


def scroll_table_action(surface: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        _row, element = fixture_table_row(page)
        return {"scroll": {"ref": current_ref(surface, revision, element.node_id), "direction": "down", "pages": 1}}
    return build


def click_button_action(surface: str, label: str, description: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        button = single_element(
            page,
            lambda element: element.tag == "AXButton" and element.text == label,
            description,
        )
        return {"click": {"ref": current_ref(surface, revision, button.node_id)}}
    return build


def expand_outline_action(surface: str) -> ActionBuilder:
    def build(page: Page, revision: int) -> dict[str, Any]:
        outline = next((collection for collection in page.collections if collection.kind == "list"), None)
        assert outline is not None, "fixture outline collection is missing"
        row = next((item for item in outline.rows if "Fixture parent" in row_text(item) and item.expanded is False), None)
        assert row is not None, "collapsed fixture outline row is missing"
        element = element_for_row(page, row)
        return {"expand": {"ref": current_ref(surface, revision, element.node_id), "expanded": True}}
    return build


def assert_fixture_initial_state(page: Page) -> None:
    popup = single_element(page, lambda element: element.tag == "AXPopUpButton", "the fixture popup")
    assert popup.value == "Popup One"
    assert any(element.text == "Open Fixture Sheet" for element in page.elements)


def exercise_fixture_text_actions(core: GrounderCore, latencies: dict[str, list[float]], adapter: AXAdapter, surface: str) -> None:
    act_with_revision_refresh(core, latencies, adapter, surface, lambda _page, _revision: {"focus": {}})
    act_with_revision_refresh(core, latencies, adapter, surface, focus_textbox_action(surface))
    typed, _page = act_with_revision_refresh(core, latencies, adapter, surface, type_textbox_action(surface, "fixture input"))
    assert typed["data"]["readback"]["value"] == "fixture input"
    act_with_revision_refresh(core, latencies, adapter, surface, focus_textbox_action(surface))
    act_with_revision_refresh(core, latencies, adapter, surface, lambda _page, _revision: {"key": {"chord": "x"}})
    assert "x" in textbox_value(adapter, surface)


def exercise_fixture_control_actions(core: GrounderCore, latencies: dict[str, list[float]], adapter: AXAdapter, surface: str) -> None:
    checked, _page = act_with_revision_refresh(core, latencies, adapter, surface, checkbox_action(surface))
    assert checked["data"]["readback"]["checked"] is True
    radio, _page = act_with_revision_refresh(core, latencies, adapter, surface, radio_action(surface))
    assert radio["data"]["readback"]["checked"] is True
    selected, _page = act_with_revision_refresh(core, latencies, adapter, surface, select_table_action(surface))
    assert selected["data"]["readback"]["selected"] is True
    expanded, _page = act_with_revision_refresh(core, latencies, adapter, surface, expand_outline_action(surface))
    assert expanded["data"]["readback"]["expanded"] is True
    act_with_revision_refresh(core, latencies, adapter, surface, scroll_table_action(surface))


def exercise_fixture_modal_sheet(core: GrounderCore, latencies: dict[str, list[float]], adapter: AXAdapter, surface: str) -> None:
    act_with_revision_refresh(
        core,
        latencies,
        adapter,
        surface,
        click_button_action(surface, "Open Fixture Sheet", "the fixture sheet button"),
    )
    assert single_element(
        adapter.snapshot(surface),
        lambda element: element.text == "Close Sheet",
        "the open fixture modal sheet",
    )
    act_with_revision_refresh(
        core,
        latencies,
        adapter,
        surface,
        click_button_action(surface, "Close Sheet", "the fixture sheet close button"),
    )
    assert not any(element.text == "Close Sheet" for element in adapter.snapshot(surface).elements)


def exercise_fixture_menu(core: GrounderCore, latencies: dict[str, list[float]], adapter: AXAdapter, surface: str) -> None:
    menued, _page = act_with_revision_refresh(
        core,
        latencies,
        adapter,
        surface,
        lambda _page, _revision: {"menu": {"path": ["Fixture", "Mark Ready"]}},
    )
    assert menued["data"]["dispatched"] is True
    page = adapter.snapshot(surface)
    assert any(element.text == "Status: ready" for element in page.elements)


def test_live_fixture_exercises_every_native_action(latency_report, fixture_binary):
    proc = launch_fixture(fixture_binary)
    adapter = AXAdapter(opener=lambda app: None, open_timeout=0.5)
    core = GrounderCore(adapter)
    try:
        surface = adapter.register_process(proc.pid, FIXTURE_APP, FIXTURE_TITLE)
        ready = wait_for(lambda: snapshot_if(adapter, surface, lambda page: bool(page.elements)), timeout=8)
        assert ready is not None, "fixture process did not expose its accessible window"
        assert_fixture_initial_state(wait_stable_snapshot(adapter, surface))
        exercise_fixture_text_actions(core, latency_report, adapter, surface)
        exercise_fixture_control_actions(core, latency_report, adapter, surface)
        exercise_fixture_modal_sheet(core, latency_report, adapter, surface)
        exercise_fixture_menu(core, latency_report, adapter, surface)
    finally:
        core.close()
        stop_fixture(proc)


def test_live_fixture_window_visual_reads(fixture_binary, monkeypatch):
    """Fixture-only window capture: full screenshot, element crop and OCR of known visible text.

    Never synthesizes clicks on the host; skips with details when Screen Recording permission is missing.
    Capture temporaries stay inside the ignored fixture .build tree; adapters remove them after use.
    """
    capture_dir = REPO / "grounder" / "extract" / "macos" / ".build" / "test-images"
    capture_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", str(capture_dir))
    proc = launch_fixture(fixture_binary)
    adapter = AXAdapter(opener=lambda app: None, open_timeout=0.5)
    core = GrounderCore(adapter)
    try:
        surface = adapter.register_process(proc.pid, FIXTURE_APP, FIXTURE_TITLE)
        ready = wait_for(lambda: snapshot_if(adapter, surface, lambda page: bool(page.elements)), timeout=8)
        assert ready is not None, "fixture process did not expose its accessible window"
        wait_stable_snapshot(adapter, surface)
        shot = core.screenshot(surface)
        if shot.get("error", {}).get("code") == "permission_denied":
            pytest.skip(f"screen recording permission is not granted: {shot['error']}")
        assert "error" not in shot, shot
        data = shot["data"]
        assert str(data.get("path", "")).endswith(".png"), data
        frame = data["coordinate_frame"]
        assert frame["scope"] == "window"
        assert frame["pid"] == proc.pid
        width, height = frame["viewport"]
        assert width > 0 and height > 0

        page = adapter.snapshot(surface)
        target = single_element(page, lambda element: element.text == "Open Fixture Sheet", "the sheet button")
        state = core.states[surface]
        ref = next((ref for ref, element in state.refs.items() if getattr(element, "node_id", None) == target.node_id), None)
        assert ref, f"no live ref for {target.node_id}"
        crop = core.screenshot(surface, ref=ref)
        if crop.get("error", {}).get("code") == "permission_denied":
            pytest.skip(f"screen recording permission is not granted: {crop['error']}")
        assert "error" not in crop, crop
        crop_frame = crop["data"]["coordinate_frame"]
        assert crop_frame["scope"] == "element"
        assert crop_frame["viewport"][0] < width and crop_frame["viewport"][1] < height

        ocr = core.ocr(surface)
        if ocr.get("error", {}).get("code") == "permission_denied":
            pytest.skip(f"screen recording permission is not granted: {ocr['error']}")
        assert "error" not in ocr, ocr
        lines = [str(line.get("text", "")) for line in ocr["data"]["lines"]]
        assert any("Open Fixture Sheet" in line for line in lines), f"fixture label missing from OCR lines: {lines!r}"
    finally:
        core.close()
        stop_fixture(proc)
