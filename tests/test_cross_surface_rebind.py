"""Round 23: cross-surface ref survival — the four safety cases."""
import sys
sys.path.insert(0, '/Users/nhestrompia/Projects/tiny-grounder-round8')

from grounder.records import Element, Page
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.refs import SurfaceState, commit_page


def make_page(title, elements):
    return Page("p", "uia://w", "app", title, [800, 600], [800, 600], elements)


class FakeUiaAdapter:
    """Minimal uia-shaped adapter: live scan + extraction over scripted windows."""
    name = "uia"

    def __init__(self, windows):
        # windows: {hwnd: {"title": str, "elements": [...]}}
        self.windows = windows
        self._surfaces = {}

    def surfaces(self):
        out = []
        for hwnd, info in self.windows.items():
            sid = f"uia-{hwnd}"
            self._surfaces[sid] = {"id": sid, "title": info["title"]}
            out.append({"id": sid, "title": info["title"], "app": "42", "handle": hwnd,
                        "kind": "desktop.window", "adapter": "uia"})
        return out

    def list_surfaces(self):
        return self.surfaces()

    def extract(self, sid):
        hwnd = int(sid.removeprefix("uia-"))
        info = self.windows[hwnd]
        return make_page(info["title"], info["elements"])


def core_with(windows):
    adapter = FakeUiaAdapter(windows)
    core = GrounderCore.__new__(GrounderCore)
    core.adapters = {"uia": adapter}
    core.states = {}
    core.relevance_oracle = None
    return core, adapter


def test_recreated_window_rebinds():
    # Old window uia-100 dead; recreated as uia-200, same title, digest present exactly once.
    cb = Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")
    core, adapter = core_with({200: {"title": "Simple Preferences", "elements": [cb]}})
    live = SurfaceState("uia-200", adapter="uia", kind="desktop.window")
    commit_page(live, make_page("Simple Preferences", [cb]))
    core.states["uia-200"] = live
    # dead surface state with the old title in core memory
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")]))
    core.states["uia-100"] = dead
    scan = adapter.surfaces()
    for item in scan:
        item["pid"] = 42
        item["exe_base"] = "vlc.exe"
    core._rebind_live_scan = scan
    core._surface_process_index = {"uia-100": {"pid": 42, "exe_base": "vlc.exe"}}
    out = core._dead_surface_rebind("uia-100:r1:uia-habc12345")
    assert out is not None and out["surface"] == "uia-200", out


def test_two_lookalike_windows_do_not_rebind():
    cb = Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")
    core, adapter = core_with({
        200: {"title": "Simple Preferences", "elements": [cb]},
        300: {"title": "Simple Preferences", "elements": [cb]},
    })
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [cb]))
    core.states["uia-100"] = dead
    scan = adapter.surfaces()
    for item in scan:
        item["pid"] = 42
        item["exe_base"] = "vlc.exe"
    core._rebind_live_scan = scan
    core._surface_process_index = {"uia-100": {"pid": 42, "exe_base": "vlc.exe"}}
    assert core._dead_surface_rebind("uia-100:r1:uia-habc12345") is None


def test_other_app_does_not_rebind():
    cb = Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")
    core, adapter = core_with({200: {"title": "Untitled - Notepad", "elements": [cb]}})
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [cb]))
    core.states["uia-100"] = dead
    core._rebind_live_scan = adapter.surfaces()
    assert core._dead_surface_rebind("uia-100:r1:uia-habc12345") is None


def test_missing_digest_keeps_error():
    other = Element(0, "checkbox", "Some other control", node_id="uia-h99999999", source="uia")
    core, adapter = core_with({200: {"title": "Simple Preferences", "elements": [other]}})
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")]))
    core.states["uia-100"] = dead
    core._rebind_live_scan = adapter.surfaces()
    assert core._dead_surface_rebind("uia-100:r1:uia-habc12345") is None


def test_ambiguous_digest_does_not_rebind():
    dupes = [
        Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia"),
        Element(1, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia"),
    ]
    core, adapter = core_with({200: {"title": "Simple Preferences", "elements": dupes}})
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [dupes[0]]))
    core.states["uia-100"] = dead
    core._rebind_live_scan = adapter.surfaces()
    assert core._dead_surface_rebind("uia-100:r1:uia-habc12345") is None


def test_alive_surface_does_not_rebind():
    cb = Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")
    core, adapter = core_with({100: {"title": "Simple Preferences", "elements": [cb]}})
    core._rebind_live_scan = adapter.surfaces()
    assert core._dead_surface_rebind("uia-100:r1:uia-habc12345") is None


def test_same_title_different_process_does_not_rebind():
    # Same window title, but the candidate belongs to a different process image: never rebind.
    cb = Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")
    core, adapter = core_with({200: {"title": "Simple Preferences", "elements": [cb]}})
    live = SurfaceState("uia-200", adapter="uia", kind="desktop.window")
    commit_page(live, make_page("Simple Preferences", [cb]))
    core.states["uia-200"] = live
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")]))
    core.states["uia-100"] = dead
    scan = adapter.surfaces()
    for item in scan:
        item["pid"] = 999
        item["exe_base"] = "evil twin.exe"
    core._rebind_live_scan = scan
    core._surface_process_index = {"uia-100": {"pid": 42, "exe_base": "vlc.exe"}}
    assert core._dead_surface_rebind("uia-100:r1:uia-habc12345") is None


def test_same_process_image_rebinds_after_pid_change():
    # Process restarted (new PID) but the exe image matches: rebind is still safe.
    cb = Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")
    core, adapter = core_with({200: {"title": "Simple Preferences", "elements": [cb]}})
    live = SurfaceState("uia-200", adapter="uia", kind="desktop.window")
    commit_page(live, make_page("Simple Preferences", [cb]))
    core.states["uia-200"] = live
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")]))
    core.states["uia-100"] = dead
    scan = adapter.surfaces()
    for item in scan:
        item["pid"] = 777
        item["exe_base"] = "vlc.exe"
    core._rebind_live_scan = scan
    core._surface_process_index = {"uia-100": {"pid": 42, "exe_base": "vlc.exe"}}
    out = core._dead_surface_rebind("uia-100:r1:uia-habc12345")
    assert out is not None and out["surface"] == "uia-200", out


def test_unknown_process_record_fails_closed():
    cb = Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")
    core, adapter = core_with({200: {"title": "Simple Preferences", "elements": [cb]}})
    live = SurfaceState("uia-200", adapter="uia", kind="desktop.window")
    commit_page(live, make_page("Simple Preferences", [cb]))
    core.states["uia-200"] = live
    dead = SurfaceState("uia-100", adapter="uia", kind="desktop.window")
    commit_page(dead, make_page("Simple Preferences", [Element(0, "checkbox", "Show playlist tree", node_id="uia-habc12345", source="uia")]))
    core.states["uia-100"] = dead
    core._rebind_live_scan = adapter.surfaces()
    core._surface_process_index = {}  # no record for the dead window
    assert core._dead_surface_rebind("uia-100:r1:uia-habc12345") is None
