"""When app and window titles coincide, a bare app name can reopen a closed window."""

import pytest

from grounder.extract.ax import AxdumpError
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from tests.test_server_desktop import fixture_page


def test_bare_app_name_can_reopen_a_closed_window_with_the_same_title():
    opened = []
    closed = False

    def dump(**kwargs):
        if closed:
            raise AxdumpError("pid 42 has no accessible window (is it running, on screen and not minimised?)", 3)
        page = fixture_page()
        page.title = "Fixture App"
        page.elements[0].text = "Reopened" if opened else "Original"
        return page

    def activate(app):
        nonlocal closed
        opened.append(app)
        adapter._reopened_apps.add(app)
        closed = False

    def focus(**kwargs):
        raise AdapterError("unavailable", "pid 42 has no accessible window (is it running, on screen and not minimised?)")

    adapter = AXAdapter(opener=activate, dumper=dump, action_runner=focus)
    surface = adapter._register("Fixture App")
    core = GrounderCore(adapter)
    try:
        assert "error" not in core.snapshot(surface=surface)
        state = core.states[surface]
        assert state.page.elements[0].text == "Original"
        closed = True
        assert core.snapshot(surface=surface)["error"]["code"] == "unavailable"
        result = core.open("fixture app", detail="compact")
        assert "error" not in result, result
        assert opened == ["Fixture App"]
        assert result["surface"] == surface
        assert state.page.elements[0].text == "Reopened"
    finally:
        core.close()


@pytest.mark.parametrize("case", ["window", "pid_window", "different_app", "other_process", "explicit_surface"])
def test_open_preserves_exact_window_and_process_targets(case):
    adapter = AXAdapter(opener=lambda app: pytest.fail("must not reopen by application name"),
                        dumper=lambda **kwargs: fixture_page(), action_runner=lambda **kwargs: {"ok": True})
    app = "Other" if case == "different_app" else "Fixture"
    title = "Fixture" if case in {"window", "pid_window", "different_app"} else ""
    sid = adapter._register(app, title, pid=42 if case == "pid_window" else None)
    if case == "other_process":
        second = adapter._register(app, pid=43)
        adapter._surfaces[second]["title"] = "Second"
    core = GrounderCore(adapter)
    try:
        if case == "explicit_surface":
            result = core.open({"surface": sid}, detail="compact")
            assert result.get("surface") == sid and "error" not in result
        else:
            assert core._desktop_app_fallback_target("Fixture", prefer_desktop=True) == {"surface": sid}
    finally:
        core.close()


def test_bare_app_name_cannot_activate_a_different_copy_of_a_pid_bound_surface():
    calls = []
    adapter = AXAdapter(opener=lambda app: pytest.fail("name-based activation could target a different process"),
                        dumper=lambda **kwargs: fixture_page(),
                        action_runner=lambda **kwargs: calls.append(kwargs) or {"ok": True})
    sid = adapter._register("Fixture", pid=42)
    core = GrounderCore(adapter)
    try:
        result = core.open("Fixture", detail="compact")
        assert "error" not in result and result["surface"] == sid
        assert [(call["pid"], call["action"]["op"]) for call in calls] == [(42, "focus")]
    finally:
        core.close()
