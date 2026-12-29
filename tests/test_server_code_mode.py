from __future__ import annotations

import grounder_tool.server.code_mode as code_mode
from tests.test_server_snapshot_first import nav_server, web_core  # noqa: F401 - imported pytest fixtures


def test_run_reads_rows_and_returns_receipt(web_core, nav_server):
    out = web_core.run(
        f"await open('{nav_server}/skin');"
        "const r = await rows('Products', {columns:['Name','Price'], limit:2});"
        "return r.rows;"
    )
    assert "error" not in out, out
    assert out["kind"] == "run"
    assert out["data"]["returned"] == [["Alpha", 19.99], ["Beta", 10]]
    receipt = out["receipt"]
    assert receipt["operation_count"] == 2
    assert receipt["effects"]["navigations"] == 1
    assert receipt["effects"]["reads"] == 1
    assert receipt["operations"][-1]["rows"] == 2
    assert receipt["operations"][-1]["duration_ms"] >= 0


def test_run_page_evaluate_returns_value_and_blocks_writes(web_core, nav_server):
    out = web_core.run(f"await open('{nav_server}/skin'); return await page.evaluate('document.title');")
    assert "error" not in out, out
    assert out["data"]["returned"] == "Skin Care"

    denied = web_core.run("return await page.evaluate(\"document.body.innerHTML='x'\")")
    assert denied["error"]["code"] == "script_error"
    assert "read-only" in denied["error"]["detail"]
    assert denied["receipt"]["operations"][0]["error"] == "unsupported"


def test_run_allows_verified_batch_fill_but_not_arbitrary_clicks(web_core, nav_server):
    fill = web_core.run(
        f"await open('{nav_server}/options');"
        "return await act({op:'fill', fields:[{name:'From', text:'01/01/2024'}]});"
    )
    assert "error" not in fill, fill
    assert fill["receipt"]["effects"]["fills"] == 1

    click = web_core.run("return await act({op:'click', ref:'web-1:r1:n1'})")
    assert click["error"]["code"] == "script_error"
    assert "verified batch form fills" in click["error"]["detail"]
    assert click["receipt"]["effects"]["fills"] == 0


def test_run_reports_syntax_and_reference_errors_with_location(web_core):
    missing = web_core.run("return missing.value;")
    assert missing["error"]["code"] == "script_error"
    assert "missing" in missing["error"]["detail"]
    assert missing["error"]["line"] == 1
    assert "corrected_example" not in missing["error"]

    syntax = web_core.run("const x = ;")
    assert syntax["error"]["code"] == "script_error"
    assert syntax["error"]["line"] == 1
    assert syntax["error"]["column"] is not None


def test_run_enforces_time_and_output_limits(web_core, monkeypatch):
    monkeypatch.setattr(code_mode, "MAX_RUNTIME_SECONDS", 0.4)
    timeout = web_core.run("while (1) {}")
    assert timeout["error"]["code"] == "timeout"
    assert "terminated" in timeout["error"]["detail"]

    monkeypatch.setattr(code_mode, "MAX_RUNTIME_SECONDS", 20.0)
    monkeypatch.setattr(code_mode, "MAX_OUTPUT_CHARS", 80)
    output = web_core.run("return 'x'.repeat(500)")
    assert output["error"]["code"] == "output_limit"
    assert "smaller aggregate" in output["error"]["detail"]


def test_run_uses_same_read_api_over_serialized_ax_fixture():
    from tests.test_server_desktop import fixture_page
    from grounder_tool.server.ax import AXAdapter
    from grounder_tool.server.core import GrounderCore

    adapter = AXAdapter(opener=lambda app: None, dumper=lambda *, app: fixture_page(), open_timeout=0.1)
    core = GrounderCore(adapter)
    try:
        out = core.run("await open({app:'Finder'}); const r=await rows('Files',{columns:['Name','Size']}); return r.rows;")
        assert "error" not in out, out
        assert out["data"]["returned"] == [["alpha.txt", {"value": 2, "unit": "MB"}], ["beta.txt", {"value": 4, "unit": "MB"}]]
        assert out["receipt"]["coverage"]["surfaces"] == ["ax-finder"]
    finally:
        core.close()


def test_run_verified_fill_and_identity_over_serialized_uia_fixture():
    import json
    from grounder.extract.uia import page_from_tree
    from grounder.records import Element
    from grounder_tool.server.core import GrounderCore

    class SerializedUIAAdapter:
        name = "desktop-uia-fixture"
        capabilities = {"extract": True, "open_app": True, "fill": True, "type": True, "set_checked": True}
        capability_notes = {}

        def __init__(self):
            raw = json.loads(open("tests/fixtures/uia/settings_toggles.json").read())
            self.page = page_from_tree(raw, "uia-settings", "fixture")
            self.page.elements.append(Element(90, "textbox", "Name", "Settings", "edit", node_id="uia-name", enabled=True))
            self.surface = "uia-settings"
            self.dispatched = []

        def list_surfaces(self):
            return [{"id": self.surface, "kind": "desktop.window", "title": "Settings", "active": True}]

        def open(self, target, disposition="current"):
            return self.surface

        def open_target(self, kind, target, disposition="current"):
            return self.surface

        def extract(self, surface):
            return self.page

        def body_text(self, surface):
            return "Settings"

        def screenshot(self, surface):
            return b"png", {"viewport": [800, 600]}

        def resolve(self, surface, node_id):
            element = next((item for item in self.page.elements if item.node_id == node_id), None)
            return None if element is None else {"enabled": element.enabled, "modal_owner": True, "visible": True, "value": element.value}

        def dispatch(self, surface, action, node_id=None):
            self.dispatched.append((action, node_id))
            return {"before": {}, "after": {}}

        def close(self):
            pass

    adapter = SerializedUIAAdapter()
    core = GrounderCore(adapter)
    try:
        script = "await open({app:'Settings'}); await act({op:'fill',fields:[{name:'Name',text:'Ada'}]}); return 'filled';"
        out = core.run(script)
        assert "error" not in out, out
        assert out["data"]["returned"] == "filled"
        assert out["receipt"]["effects"]["fills"] == 1
        assert adapter.dispatched
    finally:
        core.close()


def test_run_exposes_time_left_and_returns_checkpoint_on_timeout(web_core, monkeypatch):
    monkeypatch.setattr(code_mode, "MAX_RUNTIME_SECONDS", 0.5)
    out = web_core.run(
        "checkpoint({done:['a'], answer:'partial'}, {remaining:['b','c'], hint:'continue with item b'});"
        "if (timeLeft() <= 0 || timeLeft() > 1000) throw new Error('bad timeLeft');"
        "while (1) {}"
    )
    assert out["error"]["code"] == "timeout"
    assert out["data"]["partial"] is True
    assert out["data"]["checkpoint"] == {"done": ["a"], "answer": "partial"}
    assert out["data"]["continuation"]["remaining"] == ["b", "c"]
    assert out["receipt"]["effects"]["checkpoints"] == 1


def test_run_errors_are_contextual_not_generic_examples(web_core):
    missing = web_core.run("return missing.value;")
    error = missing["error"]
    assert "corrected_example" not in error
    assert error["failing_line"] == "return missing.value;"
    assert error["message"]

    correction = web_core.run("return await read_rows('Products')")
    assert correction["error"]["corrected_example"] == "return await rows('Products')"
    assert correction["error"]["api_signature"] == "rows(collection, options?)"


def test_run_operation_error_includes_api_signature_and_operation_context(web_core, nav_server):
    out = web_core.run(f"await open('{nav_server}/skin'); return await rows('No such collection')")
    assert out["error"]["code"] == "script_error"
    assert out["error"]["operation_error"]["code"] == "unknown_collection"
    assert out["error"]["api_signature"] == "rows(collection, options?)"
    assert "corrected_example" not in out["error"]


def test_fetch_rows_reads_static_same_origin_tables_in_one_scripted_operation(web_core, nav_server):
    out = web_core.run(
        f"await open('{nav_server}/');"
        f"const r = await fetchRows('{nav_server}/skin', 'Products', {{columns:['Name','Price'], limit:2}});"
        "return {rows:r.rows, keys:r.row_keys, links:r.links};"
    )
    assert "error" not in out, out
    returned = out["data"]["returned"]
    assert returned["rows"] == [["Alpha", 19.99], ["Beta", 10]]
    assert returned["keys"][:2]
    assert isinstance(returned["links"], dict)
    assert out["receipt"]["effects"]["fetch_rows"] == 1
    assert out["receipt"]["operation_count"] == 2


def test_fetch_rows_accepts_url_arrays_and_refuses_cross_origin(web_core, nav_server):
    out = web_core.run(
        f"await open('{nav_server}/');"
        f"const r = await fetchRows(['{nav_server}/skin','{nav_server}/skin'], 'Products', {{columns:['Name'], limit:1}});"
        "return r.map(x => x.rows);"
    )
    assert "error" not in out, out
    assert out["data"]["returned"] == [[["Alpha"]], [["Alpha"]]]

    denied = web_core.run(f"await open('{nav_server}/'); return await fetchRows('http://localhost/skin', 'Products')")
    assert denied["error"]["code"] == "script_error"
    assert denied["error"]["operation_error"]["code"] == "navigation_refused"


def test_run_error_and_output_limit_preserve_checkpoint_as_partial(web_core, monkeypatch):
    failed = web_core.run("checkpoint({done: 1}, {remaining: [2]}); throw new Error('boom')")
    assert failed["error"]["code"] == "script_error"
    assert failed["data"] == {
        "partial": True,
        "checkpoint": {"done": 1},
        "continuation": {"remaining": [2]},
    }

    monkeypatch.setattr(code_mode, "MAX_OUTPUT_CHARS", 100)
    limited = web_core.run("checkpoint({done: 1}); return 'x'.repeat(500)")
    assert limited["error"]["code"] == "output_limit"
    assert limited["data"]["partial"] is True
    assert limited["data"]["checkpoint"] == {"done": 1}
    assert "hint" in limited["data"]["continuation"]


def test_run_operation_limit_preserves_checkpoint_as_partial(web_core, nav_server):
    script = (
        "checkpoint({done: 2}, {remaining: [3]});"
        f"await open('{nav_server}/skin');"
        "for (let i = 0; i < 105; i++) await rows('Products', {limit: 1});"
    )
    out = web_core.run(script)
    assert out["error"]["code"] == "script_error"
    assert out["error"]["operation_error"]["code"] == "operation_limit"
    assert out["data"]["partial"] is True
    assert out["data"]["checkpoint"] == {"done": 2}
    assert out["data"]["continuation"] == {"remaining": [3]}
    assert out["receipt"]["operation_count"] == 100


def test_rows_omitted_and_null_max_pages_use_full_static_indexing():
    from grounder_tool.server.core import GrounderCore
    from tests.test_round6_static_population import StaticScriptedAdapter, static_page_fixture

    core = GrounderCore(StaticScriptedAdapter(static_page_fixture(total=25)))
    try:
        omitted = core.run("const r=await rows('Products',{columns:['title'],scope:'traverse'}); return {rows:r.rows.length, complete:r.coverage.complete};")
        assert "error" not in omitted, omitted
        assert omitted["data"]["returned"] == {"rows": 25, "complete": True}

        explicit_null = core.run("const r=await rows('Products',{columns:['title'],scope:'traverse',max_pages:null}); return r.coverage.complete;")
        assert "error" not in explicit_null, explicit_null
        assert explicit_null["data"]["returned"] is True
    finally:
        core.close()


def test_rows_boolean_max_pages_is_rejected_as_invalid_argument():
    from grounder_tool.server.core import GrounderCore
    from tests.test_round6_static_population import StaticScriptedAdapter, static_page_fixture

    core = GrounderCore(StaticScriptedAdapter(static_page_fixture(total=3)))
    try:
        out = core.run("return await rows('Products',{columns:['title'],scope:'traverse',max_pages:true});")
        assert out["error"]["code"] == "script_error"
        assert out["error"]["operation_error"]["code"] == "invalid_argument"
        assert "max_pages" in out["error"]["operation_error"]["detail"]
    finally:
        core.close()


def test_open_rows_uses_standard_arrival_and_reports_both_operations(web_core, nav_server):
    out = web_core.run(
        f"return await openRows('{nav_server}/skin', 'Products', {{columns:['Name','Price'], limit:2}});"
    )
    assert "error" not in out, out
    result = out["data"]["returned"]
    assert result["rows"] == [["Alpha", 19.99], ["Beta", 10]]
    assert result["open"]["data"]["status"] == "arrived"
    assert result["open"]["surface"] == out["receipt"]["operations"][1]["surface"]
    assert "coverage" in result
    assert out["receipt"]["operation_count"] == 2
    assert out["receipt"]["effects"]["navigations"] == 1
    assert out["receipt"]["effects"]["reads"] == 1


def test_open_rows_real_http_error_cannot_read_the_error_document(web_core, nav_server):
    out = web_core.run(f"return await openRows('{nav_server}/missing','Products');")
    failure = out["error"]["operation_error"]
    assert failure["code"] == "open_not_ready"
    assert failure["open"]["data"]["http_status"] == 404
    assert out["receipt"]["effects"]["reads"] == 0
    assert out["receipt"]["operation_count"] == 1
