"""Offline synthetic bridge and QuickJS coverage for the composed open/read helper."""
from copy import deepcopy
import json
from types import SimpleNamespace
import time

import pytest

from grounder_tool.server import code_mode
from grounder_tool.server.errors import ServerError


class SyntheticCore:
    def __init__(self):
        self.adapters = {"web": SimpleNamespace(name="web")}
        self.states = {sid: SimpleNamespace(id=sid, adapter="web") for sid in ("opened", "other")}
        self.active = "other"
        self.calls = []
        self.resolve_error = None
        self.open_error = None
        self.read_error = None
        self.arrival = {
            "surface": "opened", "revision": 3, "kind": "open",
            "data": {"status": "arrived", "identity": {"url": "https://example.test/items"},
                     "collection": {"name": "Items", "ready": True},
                     "requested_predicates": [{"type": "destination", "satisfied": True}]},
        }

    def _multi_platform(self):
        return False

    def _resolve_surface(self, surface, **kwargs):
        if self.resolve_error and surface is None:
            raise ServerError(self.resolve_error, "synthetic resolution failure")
        if surface is not None and surface not in self.states:
            raise ServerError("unknown_surface", "target disappeared")
        return self.states[surface or self.active]

    def _error_envelope(self, surface, error, **kwargs):
        return {"surface": surface, "revision": 0, "error": {
            "code": error.code, "detail": error.detail,
            **({"recovery": error.recovery} if error.recovery is not None else {}),
        }}

    def open(self, destination, **kwargs):
        self.calls.append(("open", destination, kwargs))
        if self.open_error:
            return self._error_envelope("", ServerError(self.open_error, "navigation failed"))
        # Active selection changed independently of the surface returned by open.
        self.active = "other"
        return deepcopy(self.arrival)

    def read_rows(self, collection, **kwargs):
        self.calls.append(("rows", collection, kwargs))
        if self.read_error:
            return self._error_envelope("opened", ServerError(self.read_error, "read failed"))
        return {"surface": kwargs["surface"], "revision": 3, "kind": "rows",
                "data": {"collection": collection, "rows": [["one"]],
                         "coverage": {"complete": False}, "cursor": "continue-1"},
                "next": {"tool": "read_rows", "arguments": {"cursor": "continue-1"}}}

    def act(self, action, **kwargs):
        raise AssertionError("unsupported actions must never dispatch")


def evaluate(core, script, monkeypatch=None, **limits):
    import quickjs

    for name, value in limits.items():
        monkeypatch.setattr(code_mode, name, value)
    bridge = code_mode._HostBridge(core)
    context = quickjs.Context()
    context.add_callable("__grounderHost", bridge)
    final = code_mode._evaluate_child_script(context, script, time.monotonic())
    receipt = bridge.receipt()
    if final["status"] == "ok":
        return code_mode._success_result(final, script, receipt, 0)
    return code_mode._final_script_error(final, script, receipt)


SCRIPT = "return await openRows('https://example.test/items', 'Items', {columns:['Name'], limit:2, scope:'traverse'});"


def test_success_pins_surface_and_keeps_arrival_coverage_and_continuation():
    core = SyntheticCore()
    out = evaluate(core, SCRIPT)
    assert "error" not in out, out
    result = out["data"]["returned"]
    assert result["rows"] == [["one"]]
    assert result["open"] == core.arrival
    assert result["coverage"] == {"complete": False}
    assert result["cursor"] == "continue-1"
    assert result["next"]["arguments"]["cursor"] == "continue-1"
    assert core.calls[0][2]["stability"] == "standard"
    assert core.calls[1][2]["surface"] == "opened"
    assert core.calls[1][2]["columns"] == ["Name"]
    assert core.calls[1][2]["limit"] == 2
    assert core.calls[1][2]["scope"] == "traverse"
    receipt = out["receipt"]
    assert [op["op"] for op in receipt["operations"]] == ["open", "rows"]
    assert receipt["effects"]["navigations"] == receipt["effects"]["reads"] == 1
    assert receipt["coverage"] == {"surfaces": ["opened"], "collections": ["Items"]}


@pytest.mark.parametrize("url", ["/items", "items", "file:///items", "javascript:alert(1)", "https:items", "https:///items", "https://example.test/has space", "https://example.test\\evil", "https://@", "https://example.test:bad"])
def test_only_absolute_http_urls_before_navigation(url):
    core = SyntheticCore()
    out = evaluate(core, f"return await openRows({json.dumps(url)}, 'Items');")
    assert out["error"]["operation_error"]["code"] == "invalid_argument"
    assert core.calls == []


@pytest.mark.parametrize("options", ["{surface:'other'}", "{cursor:null}", "{target:'other'}", "{url:'https://other.test'}", "{stability:'quick'}", "{disposition:'bad'}", "{reload:true}", "{platform:'desktop'}", "{open:{disposition:'new'}}", "null", "[]", "{typo:1}"])
def test_conflicts_and_unsupported_options_rejected_before_navigation(options):
    core = SyntheticCore()
    out = evaluate(core, f"return await openRows('https://example.test/items', 'Items', {options});")
    assert out["error"]["operation_error"]["code"] == "invalid_argument"
    assert core.calls == []


@pytest.mark.parametrize("change", [
    {"status": "http_error", "http_status": 404, "error": "HTTP 404"},
    {"status": "partial"}, {"status": "pending"}, {"status": "failed"},
    {"collection": {"ready": False}}, {"collection": {"state": "loading"}},
    {"requested_predicates": [{"satisfied": False}]},
    {"filter_results": [{"satisfied": False}]}, {"http_status": 500},
])
def test_unsafe_arrival_never_reads_and_preserves_evidence(change):
    core = SyntheticCore()
    core.arrival["data"].update(change)
    core.arrival["data"]["next_call"] = {"tool": "snapshot", "arguments": {"surface": "opened"}}
    out = evaluate(core, SCRIPT)
    assert out["error"]["operation_error"]["code"] == "open_not_ready"
    assert out["error"]["operation_error"]["open"] == core.arrival
    assert [call[0] for call in core.calls] == ["open"]
    assert out["receipt"]["effects"]["reads"] == 0


@pytest.mark.parametrize("surface", [None, "", "disappeared"])
def test_missing_or_closed_surface_never_falls_back_to_active(surface):
    core = SyntheticCore()
    core.arrival["surface"] = surface
    out = evaluate(core, SCRIPT)
    assert "error" in out
    assert [call[0] for call in core.calls] == ["open"]


def test_navigation_error_stops_before_read():
    core = SyntheticCore()
    core.open_error = "navigation_refused"
    out = evaluate(core, SCRIPT)
    assert out["error"]["operation_error"]["code"] == "navigation_refused"
    assert [call[0] for call in core.calls] == ["open"]
    assert out["receipt"]["effects"]["navigations"] == 0


@pytest.mark.parametrize("reused,status,expected", [(True, "arrived", 0), (False, "arrived", 1), (False, "http_error", 1), (True, "http_error", 0)])
def test_navigation_accounting_includes_http_errors_but_not_reuse(reused, status, expected):
    core = SyntheticCore()
    core.arrival["data"].update(reused=reused, status=status)
    out = evaluate(core, SCRIPT)
    assert out["receipt"]["effects"]["navigations"] == expected
    assert out["receipt"]["operations"][0]["ok"] == (status == "arrived")
    assert out["receipt"]["operations"][0]["reused"] is reused
    assert out["receipt"]["effects"]["reads"] == (status == "arrived")


@pytest.mark.parametrize("script", [SCRIPT, "return await open('https://example.test/items');", "return await open({url:'https://example.test/items'});"])
def test_explicit_url_open_allows_ambiguous_inactive_web_tabs(script):
    core = SyntheticCore()
    core.resolve_error = "ambiguous_surface"
    assert "error" not in evaluate(core, script)


def test_ambiguous_native_selection_is_not_bypassed():
    core = SyntheticCore()
    core.adapters = {"ax": SimpleNamespace(name="ax", list_surfaces=lambda: [])}
    core.resolve_error = "ambiguous_surface"
    out = evaluate(core, SCRIPT)
    assert out["error"]["operation_error"]["code"] == "ambiguous_surface"
    assert core.calls == []


def test_desktop_identity_guard_still_stops_unexpected_focus():
    core = SyntheticCore()
    core.states["other"].adapter = "ax"
    core.adapters["ax"] = SimpleNamespace(name="ax", list_surfaces=lambda: [
        {"id": "other"}, {"id": "unexpected", "active": True}])
    out = evaluate(core, SCRIPT)
    assert out["error"]["operation_error"]["code"] == "unexpected_focus"
    assert core.calls == []


def test_rows_error_keeps_successful_arrival_evidence():
    core = SyntheticCore()
    core.read_error = "unknown_collection"
    out = evaluate(core, SCRIPT)
    assert out["error"]["operation_error"]["open"] == core.arrival
    assert out["error"]["operation_error"]["code"] == "unknown_collection"


def test_two_operations_use_existing_budget_and_keep_checkpoint(monkeypatch):
    core = SyntheticCore()
    out = evaluate(core, "checkpoint({done:1},{remaining:[2]});" + SCRIPT,
                   monkeypatch, MAX_OPERATIONS=1)
    assert out["error"]["operation_error"]["code"] == "operation_limit"
    assert [call[0] for call in core.calls] == ["open"]
    assert out["receipt"]["operation_count"] == 1
    assert out["data"]["continuation"] == {"remaining": [2]}
    assert out["error"]["operation_error"]["open"] == core.arrival


def test_existing_output_limit_applies(monkeypatch):
    out = evaluate(SyntheticCore(), SCRIPT, monkeypatch, MAX_OUTPUT_CHARS=50)
    assert out["error"]["code"] == "output_limit"


def test_fill_only_action_guard_is_unchanged():
    core = SyntheticCore()
    out = evaluate(core, "await openRows('https://example.test/items','Items'); return await act({op:'click'});")
    assert out["error"]["operation_error"]["code"] == "unsupported"
    assert out["receipt"]["effects"]["fills"] == 0


def test_all_supported_options_are_forwarded():
    core = SyntheticCore()
    options = {
        "columns": ["Name"], "where": [["Name", "contains", "one"]],
        "group_by": ["Name"], "measures": [{"op": "count"}],
        "sort": [{"field": "Name", "direction": "asc"}], "limit": 10,
        "scope": "traverse", "max_pages": 2, "population_time_budget_seconds": 4,
        "detail": "full", "linked": "item", "view": {"filters": []},
        "disposition": "new", "stability": "standard",
    }
    out = evaluate(core, "return await openRows('https://example.test/items','Items'," + json.dumps(options) + ");")
    assert "error" not in out, out
    open_options = {key: options[key] for key in ("view", "disposition", "stability")}
    assert core.calls[0][2] == {**open_options, "platform": None}
    assert core.calls[1][2] == {
        **{key: value for key, value in options.items() if key not in open_options},
        "surface": "opened", "cursor": None, "platform": None,
    }


def test_spawned_sandbox_retains_checkpoint_on_runtime_limit():
    core = SyntheticCore()
    core.code_timeout_seconds = 0.5
    out = code_mode.run_script(core, SCRIPT.replace("return await", "const result = await") +
                               "checkpoint(result, {remaining:['next']}); while (true) {}")
    assert out["error"]["code"] == "timeout"
    assert out["receipt"]["operation_count"] == 2
    assert out["data"]["checkpoint"]["rows"] == [["one"]]
    assert out["data"]["continuation"] == {"remaining": ["next"]}


def test_compact_open_drops_preview_only_after_success_and_full_keeps_it():
    core = SyntheticCore()
    core.arrival["data"].update(post_state={"controls": ["preview"]}, active_sort={"field": "Name"})
    compact = evaluate(core, SCRIPT)["data"]["returned"]
    assert "post_state" not in compact["open"]["data"]
    assert compact["open"]["data"]["active_sort"] == {"field": "Name"}
    full = evaluate(core, SCRIPT.replace("limit:2", "limit:2,detail:'full'"))["data"]["returned"]
    assert full["open"] == core.arrival
    assert compact["rows"] == full["rows"]
    assert compact["coverage"] == full["coverage"]


@pytest.mark.parametrize("redirect", [False, True])
def test_compact_open_omits_only_repeated_destination_evidence(redirect):
    core = SyntheticCore()
    requested = "https://example.test/items"
    observed = {"url": requested + ("/moved" if redirect else ""), "title": "Items"}
    destination = {"type": "destination", "requested": requested, "observed": observed, "satisfied": True}
    sort = {"type": "sort", "requested": {"field": "Name"}, "satisfied": True}
    core.arrival["data"].update(identity=observed, requested_predicates=[destination, sort])
    returned = evaluate(core, SCRIPT)["data"]["returned"]
    data = returned["open"]["data"]
    assert data["identity"] == observed
    assert data["requested_predicates"] == ([destination, sort] if redirect else [sort])
    if not redirect:
        assert json.dumps(returned).count(requested) == 1
