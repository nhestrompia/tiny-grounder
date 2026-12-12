"""Windows guest live check for the UIA desktop adapter.

The checker uses only disposable or repository-owned targets: a new Notepad document containing invented
text, an Explorer window on invented files under C:\tg-scratch, Settings pages opened read-only, and the
repository-owned WinForms fixture. It prints exactly one JSON report on stdout.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

SCRATCH_ROOT = Path(r"C:\tg-scratch")
FIXTURE_EXE = Path(r"C:\tg\grounder\extract\windows\Fixtures\GrounderFixture\bin\Release\net8.0-windows\GrounderFixture.exe")
INVENTED_TEXT = "tg-invented-uia-notepad-text"
SUPPORTED_UIA_ACTIONS = ("click", "type", "select", "set_checked", "expand", "menu", "focus", "scroll")


def measured(fn: Callable[[], Any], latencies: list[float]) -> tuple[Any, float]:
    start = time.perf_counter()
    try:
        value = fn()
    finally:
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        latencies.append(elapsed)
    return value, elapsed


def percentile(values: list[float], percent: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    position = (len(ordered) - 1) * percent / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction, 2)


def latency_summary(values: list[float]) -> dict[str, Any]:
    return {
        "count": len(values),
        "min": round(min(values), 2) if values else None,
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "max": round(max(values), 2) if values else None,
    }


def result(name: str, ok: bool, **fields: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), **fields}


def error_result(name: str, exc: BaseException) -> dict[str, Any]:
    return result(name, False, error=f"{type(exc).__name__}: {exc}")


def wait_for(predicate: Callable[[], Any], timeout: float = 5.0, interval: float = 0.1) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


def assert_safe_test_directory(path: Path) -> None:
    if path.exists():
        if not path.is_dir():
            raise RuntimeError(f"{path} exists and is not a directory")
        attributes = int(path.lstat().st_file_attributes)  # type: ignore[attr-defined]
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:  # type: ignore[attr-defined]
            raise RuntimeError(f"{path} is a reparse point; refusing to use it")
    else:
        path.mkdir(parents=True)


def close_uia_surface(surface: str) -> None:
    """Close only the exact window handle opened by this script."""
    if not surface.startswith("uia-"):
        return
    try:
        import win32con
        import win32gui

        handle = int(surface.removeprefix("uia-"))
        if win32gui.IsWindow(handle):
            win32gui.PostMessage(handle, win32con.WM_CLOSE, 0, 0)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and win32gui.IsWindow(handle) and win32gui.IsWindowVisible(handle):
                time.sleep(0.05)
    except Exception:
        pass


def close_owned_process(process: subprocess.Popen[Any] | None) -> None:
    if process is None:
        return
    try:
        if process.poll() is not None:
            return
        process.terminate()
        process.wait(timeout=3)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def compact_error(envelope: dict[str, Any]) -> str:
    error = envelope.get("error") or {}
    return str(error.get("detail") or error)


def normal_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def progress(message: str) -> None:
    print(f"[uia-live-check] {message}", file=sys.stderr, flush=True)


def find_page_element(page: Any, label: str, *, role: str | None = None) -> Any | None:
    wanted = normal_text(label)

    def role_matches(element: Any) -> bool:
        return role is None or element.role == role or element.tag.casefold() == role

    direct = []
    for element in page.elements:
        if normal_text(element.text) == wanted and role_matches(element) and element.node_id:
            direct.append(element)
    if direct:
        return direct[0]
    by_id = {element.id: element for element in page.elements}
    for collection in page.collections:
        for row in collection.rows:
            for cell in row.cells:
                if normal_text(cell.text) != wanted or cell.ref is None:
                    continue
                element = by_id.get(cell.ref)
                if element is not None and element.node_id and role_matches(element):
                    return element
    return None


def fresh_ref(core: Any, surface: str, label: str, *, role: str | None = None) -> str:
    from grounder_tool.server.refs import make_ref

    envelope = core.snapshot(surface, budget=900)
    if "error" in envelope:
        raise RuntimeError(f"snapshot failed: {compact_error(envelope)}")
    state = core.states[surface]
    page = state.page
    element = find_page_element(page, label, role=role) if page is not None else None
    if element is None:
        labels = sorted({element.text for element in (page.elements if page else []) if element.text})[:30]
        raise RuntimeError(f"control {label!r} with role {role or '*'} not exposed; visible labels include {labels}")
    return make_ref(surface, state.revision, element.node_id)


def act_core(core: Any, action: dict[str, Any], latencies: list[float]) -> tuple[dict[str, Any], float]:
    envelope, latency = measured(lambda: core.act(action), latencies)
    if "error" in envelope:
        raise RuntimeError(compact_error(envelope))
    return envelope, latency


def focus_surface(core: Any, surface: str, latencies: list[float]) -> None:
    envelope = core.snapshot(surface, budget=200)
    if "error" in envelope:
        raise RuntimeError(f"snapshot before focus failed: {compact_error(envelope)}")
    act_core(core, {"op": "focus", "surface": surface}, latencies)
    time.sleep(0.15)


def explicit_open(core: Any, target: dict[str, str], latencies: list[float]) -> tuple[str, float]:
    envelope, latency = measured(lambda: core.open(target), latencies)
    if "error" in envelope:
        raise RuntimeError(f"open({target}) failed: {compact_error(envelope)}")
    surface = str(envelope.get("surface") or "")
    if not surface:
        raise RuntimeError(f"open({target}) returned no surface")
    return surface, latency


def attempt_navigation(core: Any, surface: str, destination: str, latencies: list[float]) -> dict[str, Any]:
    focus_surface(core, surface, latencies)
    envelope, latency = measured(lambda: core.open(destination), latencies)
    if "error" in envelope:
        return {"destination": destination, "ok": False, "latency_ms": latency, "error": compact_error(envelope)}
    data = envelope.get("data") or {}
    predicates = data.get("requested_predicates") or []
    satisfied = bool(predicates and predicates[0].get("satisfied"))
    return {
        "destination": destination,
        "ok": satisfied and data.get("status") in {"arrived", "pending"},
        "status": data.get("status"),
        "latency_ms": latency,
        "path_taken": data.get("path_taken", []),
    }


def surface_ids(adapter: Any) -> set[str]:
    return {str(info["id"]) for info in adapter.surfaces()}


def wait_for_title(adapter: Any, title: str, timeout: float = 4.0) -> str | None:
    def found() -> str | None:
        matches = [str(info["id"]) for info in adapter.surfaces() if normal_text(info.get("title")) == normal_text(title)]
        return matches[0] if matches else None

    return wait_for(found, timeout=timeout)


def close_notepad_without_saving(adapter: Any, surface: str, process: subprocess.Popen[Any]) -> dict[str, bool]:
    window = adapter._window_for(surface)  # noqa: SLF001 - the checker needs exact owned-window close control.
    prompt_seen = False
    try:
        owner_pid = int(window.process_id())
    except Exception:
        owner_pid = process.pid
    try:
        window.close()
    except Exception:
        pass

    def candidate_windows() -> list[Any]:
        candidates = [window]
        try:
            for other in adapter._desktop.windows():  # noqa: SLF001 - restricted below to the exact owned Notepad process.
                try:
                    if int(other.process_id()) == owner_pid and int(other.handle) != int(window.handle):
                        candidates.append(other)
                except Exception:
                    continue
        except Exception:
            pass
        return candidates

    discard_titles = {"don't save", "do not save"}

    def click_discard_button(candidate: Any) -> bool:
        nonlocal prompt_seen
        try:
            buttons = candidate.descendants(control_type="Button")
        except Exception:
            return False
        for button in buttons:
            try:
                if normal_text(button.window_text()) not in discard_titles:
                    continue
                prompt_seen = True
                try:
                    button.invoke()
                except Exception:
                    try:
                        button.click_input()
                    except Exception:
                        pass
                return True
            except Exception:
                continue
        return False

    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if surface not in surface_ids(adapter):
            return {"closed": True, "discard_prompt_seen": prompt_seen, "forced": False}
        clicked = False
        for candidate in candidate_windows():
            if click_discard_button(candidate):
                clicked = True
                break
        time.sleep(0.05 if clicked else 0.15)
    forced = False
    if surface in surface_ids(adapter):
        forced = True
        close_owned_process(process)
    wait_for(lambda: surface not in surface_ids(adapter), timeout=2.0)
    return {"closed": surface not in surface_ids(adapter), "discard_prompt_seen": prompt_seen, "forced": forced}


def check_notepad(core: Any, adapter: Any, latencies: list[float], opened_surfaces: list[str]) -> dict[str, Any]:
    process: subprocess.Popen[Any] | None = None
    surface = ""
    before = surface_ids(adapter)
    process = subprocess.Popen(["notepad.exe"])
    surface = adapter.wait_for_new_surface(before)
    opened_surfaces.append(surface)

    envelope = core.snapshot(surface, budget=900)
    if "error" in envelope:
        raise RuntimeError(f"Notepad snapshot failed: {compact_error(envelope)}")
    state = core.states[surface]
    page = state.page
    editable = next(
        (
            element
            for element in (page.elements if page else [])
            if element.role in {"textbox", "searchbox"} and element.enabled and element.node_id
        ),
        None,
    )
    if editable is None:
        return result("notepad_type_close_without_saving", False, error="no editable UIA control found in the new Notepad window")
    initial_value = str(editable.value or "")
    if initial_value and not initial_value.startswith("tg-invented-"):
        close_notepad_without_saving(adapter, surface, process)
        return result("notepad_type_close_without_saving", False, error="Notepad contained pre-existing text; refused to type for privacy")

    from grounder_tool.server.refs import make_ref

    ref = make_ref(surface, state.revision, editable.node_id)
    action = {"op": "type", "ref": ref, "text": INVENTED_TEXT, "replace": True}
    envelope, type_latency = act_core(core, action, latencies)
    readback = (envelope.get("data") or {}).get("readback") or {}
    typed = INVENTED_TEXT in str(readback.get("value", ""))
    close_state = close_notepad_without_saving(adapter, surface, process)
    ok = typed and close_state["closed"] and not close_state["forced"]
    return result(
        "notepad_type_close_without_saving",
        ok,
        latency_ms=type_latency,
        typed_readback=typed,
        close=close_state,
        saved_file_created=False,
    )


def check_explorer(core: Any, latencies: list[float], opened_surfaces: list[str]) -> dict[str, Any]:
    assert_safe_test_directory(SCRATCH_ROOT)
    folder = Path(tempfile.mkdtemp(prefix="uia-explorer-", dir=SCRATCH_ROOT))
    surface = ""
    try:
        for name in ("tg-alpha.txt", "tg-beta.txt", "tg-gamma.txt"):
            (folder / name).write_text(f"invented {name}\n", encoding="utf-8")
        (folder / "tg-invented-subfolder").mkdir()
        surface, open_latency = explicit_open(core, {"document": str(folder)}, latencies)
        opened_surfaces.append(surface)
        envelope, snapshot_latency = measured(lambda: core.snapshot(surface, budget=1200), latencies)
        if "error" in envelope:
            raise RuntimeError(f"Explorer snapshot failed: {compact_error(envelope)}")
        page = core.states[surface].page
        row_texts = [
            cell.text
            for collection in (page.collections if page else [])
            for row in collection.rows
            for cell in row.cells
        ]
        collection_found = any("tg-alpha.txt" in text for text in row_texts)
        if not collection_found:
            return result(
                "explorer_details_collection_navigation",
                False,
                latency_ms=open_latency + snapshot_latency,
                error="invented files were not exposed as collection rows",
                collection_count=len(page.collections if page else []),
            )

        selected = False
        select_latency = 0.0
        try:
            ref = fresh_ref(core, surface, "tg-alpha.txt")
            select_envelope, select_latency = act_core(core, {"op": "select", "ref": ref}, latencies)
            readback = (select_envelope.get("data") or {}).get("readback") or {}
            selected_labels = (select_envelope.get("data") or {}).get("selected_elements") or []
            selected = readback.get("selected") is True or any("tg-alpha.txt" in item.get("label", "") for item in selected_labels)
        except Exception as exc:
            return result("explorer_details_collection_navigation", False, error=f"scratch row selection failed: {exc}")

        navigation = attempt_navigation(core, surface, "This PC", latencies)
        ok = collection_found and selected and bool(navigation.get("ok"))
        return result(
            "explorer_details_collection_navigation",
            ok,
            latency_ms=open_latency + snapshot_latency + select_latency,
            collection_found=collection_found,
            row_selection_readback=selected,
            navigation=navigation,
        )
    finally:
        if surface:
            close_uia_surface(surface)
        shutil.rmtree(folder, ignore_errors=True)


def check_settings(core: Any, latencies: list[float], opened_surfaces: list[str]) -> dict[str, Any]:
    surface = ""
    try:
        surface, open_latency = explicit_open(core, {"document": "ms-settings:multitasking"}, latencies)
        opened_surfaces.append(surface)
        envelope, snapshot_latency = measured(lambda: core.snapshot(surface, budget=1200), latencies)
        if "error" in envelope:
            raise RuntimeError(f"Settings snapshot failed: {compact_error(envelope)}")
        page = core.states[surface].page
        toggle_count = sum(1 for element in (page.elements if page else []) if element.checked is not None)
        navigation = attempt_navigation(core, surface, "Bluetooth & devices", latencies)
        ok = toggle_count > 0 and bool(navigation.get("ok"))
        return result(
            "settings_toggles_readonly_navigation",
            ok,
            latency_ms=open_latency + snapshot_latency,
            toggle_like_controls=toggle_count,
            readonly=True,
            navigation=navigation,
        )
    finally:
        if surface:
            close_uia_surface(surface)


def nested_action(results: list[dict[str, Any]], name: str, fn: Callable[[], dict[str, Any]]) -> None:
    progress(f"fixture action start {name}")
    try:
        results.append(fn())
    except Exception as exc:
        results.append(error_result(name, exc))
    progress(f"fixture action end {name}")


def check_fixture(core: Any, adapter: Any, latencies: list[float], opened_surfaces: list[str]) -> dict[str, Any]:
    if not FIXTURE_EXE.exists():
        return result(
            "fixture_action_matrix",
            False,
            error=f"fixture executable missing at {FIXTURE_EXE}; run bash runs/windows/utm/sync.sh --build-fixture on the Mac",
        )

    process: subprocess.Popen[Any] | None = None
    surface = ""
    action_results: list[dict[str, Any]] = []
    try:
        before = surface_ids(adapter)
        process = subprocess.Popen([str(FIXTURE_EXE)])
        surface = adapter.wait_for_new_surface(before)
        opened_surfaces.append(surface)

        envelope, snapshot_latency = measured(lambda: core.snapshot(surface, budget=1500), latencies)
        if "error" in envelope:
            raise RuntimeError(f"fixture snapshot failed: {compact_error(envelope)}")
        page = core.states[surface].page
        roles = {element.role for element in page.elements}
        tags = {element.tag for element in page.elements}
        collection_rows = sum(len(collection.rows) for collection in page.collections)
        extraction_ok = {"textbox", "checkbox", "radio", "combobox"}.issubset(roles) and "treeitem" in tags and collection_rows > 0
        action_results.append(result(
            "fixture_extraction",
            extraction_ok,
            latency_ms=snapshot_latency,
            roles=sorted(roles),
            collection_rows_visible=collection_rows,
        ))

        def type_check() -> dict[str, Any]:
            ref = fresh_ref(core, surface, "Fixture text", role="textbox")
            envelope, latency = act_core(core, {"op": "type", "ref": ref, "text": "tg-invented-fixture-text", "replace": True}, latencies)
            value = ((envelope.get("data") or {}).get("readback") or {}).get("value", "")
            return result("type", "tg-invented-fixture-text" in str(value), latency_ms=latency, readback=value)

        def focus_check() -> dict[str, Any]:
            envelope = core.snapshot(surface, budget=500)
            if "error" in envelope:
                raise RuntimeError(compact_error(envelope))
            _out, latency = act_core(core, {"op": "focus", "surface": surface}, latencies)
            expected_handle = int(surface.removeprefix("uia-"))
            active_handle = None
            try:
                active = adapter._active_window()  # noqa: SLF001 - verification compares the exact owned fixture window.
                active_handle = int(active.handle)
            except Exception:
                pass
            focused = active_handle == expected_handle
            return result("focus", focused, latency_ms=latency, active_handle_matches=focused)

        def checkbox_check() -> dict[str, Any]:
            ref = fresh_ref(core, surface, "Enable fixture mode", role="checkbox")
            first, first_latency = act_core(core, {"op": "set_checked", "ref": ref, "checked": True}, latencies)
            first_on = ((first.get("data") or {}).get("readback") or {}).get("checked") is True
            ref = fresh_ref(core, surface, "Enable fixture mode", role="checkbox")
            second, second_latency = act_core(core, {"op": "set_checked", "ref": ref, "checked": False}, latencies)
            second_off = ((second.get("data") or {}).get("readback") or {}).get("checked") is False
            return result("set_checked_checkbox", first_on and second_off, latency_ms=first_latency + second_latency)

        def radio_check() -> dict[str, Any]:
            ref = fresh_ref(core, surface, "Choice Beta", role="radio")
            beta, beta_latency = act_core(core, {"op": "set_checked", "ref": ref, "checked": True}, latencies)
            beta_on = ((beta.get("data") or {}).get("readback") or {}).get("checked") is True
            ref = fresh_ref(core, surface, "Choice Alpha", role="radio")
            alpha, alpha_latency = act_core(core, {"op": "set_checked", "ref": ref, "checked": True}, latencies)
            alpha_on = ((alpha.get("data") or {}).get("readback") or {}).get("checked") is True
            return result("set_checked_radio", beta_on and alpha_on, latency_ms=beta_latency + alpha_latency)

        def expand_check() -> dict[str, Any]:
            ref = fresh_ref(core, surface, "Fixture parent", role="treeitem")
            expanded, expand_latency = act_core(core, {"op": "expand", "ref": ref, "expanded": True}, latencies)
            expanded_ok = ((expanded.get("data") or {}).get("readback") or {}).get("expanded") is True
            ref = fresh_ref(core, surface, "Fixture parent", role="treeitem")
            collapsed, collapse_latency = act_core(core, {"op": "expand", "ref": ref, "expanded": False}, latencies)
            collapsed_ok = ((collapsed.get("data") or {}).get("readback") or {}).get("expanded") is False
            return result("expand", expanded_ok and collapsed_ok, latency_ms=expand_latency + collapse_latency)

        def select_check() -> dict[str, Any]:
            ref = fresh_ref(core, surface, "Fixture row 2")
            envelope, latency = act_core(core, {"op": "select", "ref": ref}, latencies)
            data = envelope.get("data") or {}
            readback = data.get("readback") or {}
            selected = readback.get("selected") is True or any(
                "Fixture row 2" in item.get("label", "") for item in data.get("selected_elements") or []
            )
            return result("select", bool(selected), latency_ms=latency, readback=readback)

        def scroll_check() -> dict[str, Any]:
            from grounder_tool.server.refs import fingerprint_page

            before_envelope = core.snapshot(surface, budget=700)
            if "error" in before_envelope:
                raise RuntimeError(compact_error(before_envelope))
            before_page = core.states[surface].page
            before_fingerprint = fingerprint_page(before_page) if before_page is not None else ""
            ref = fresh_ref(core, surface, "Fixture row 2")
            _envelope, latency = act_core(core, {"op": "scroll", "ref": ref, "direction": "down", "pages": 1}, latencies)
            after_page = core.states[surface].page
            after_fingerprint = fingerprint_page(after_page) if after_page is not None else ""
            moved = bool(before_fingerprint and after_fingerprint and before_fingerprint != after_fingerprint)
            return result("scroll", moved, latency_ms=latency, visible_geometry_changed=moved)

        def menu_wait_check() -> dict[str, Any]:
            envelope = core.snapshot(surface, budget=700)
            if "error" in envelope:
                raise RuntimeError(compact_error(envelope))
            _menu, menu_latency = act_core(core, {"op": "menu", "path": ["Fixture", "Mark Ready"], "surface": surface}, latencies)
            wait_envelope, wait_latency = measured(
                lambda: core.wait_for(surface, {"text_present": "Status: ready"}, timeout_ms=3000),
                latencies,
            )
            matched = bool((wait_envelope.get("data") or {}).get("matched")) if "error" not in wait_envelope else False
            return result("menu_and_wait", matched, latency_ms=menu_latency + wait_latency, wait_matched=matched)

        def click_modal_check() -> dict[str, Any]:
            before = surface_ids(adapter)
            ref = fresh_ref(core, surface, "Open Fixture Sheet", role="button")
            _click, click_latency = act_core(core, {"op": "click", "ref": ref}, latencies)
            modal = wait_for_title(adapter, "Fixture Modal Sheet", timeout=4.0)
            if not modal:
                return result("click_modal", False, latency_ms=click_latency, error="modal surface did not appear")
            modal_is_new = modal not in before
            opened_surfaces.append(modal)
            close_ref = fresh_ref(core, modal, "Close Sheet", role="button")
            _close, close_latency = act_core(core, {"op": "click", "ref": close_ref}, latencies)
            closed = wait_for(lambda: modal not in surface_ids(adapter), timeout=3.0)
            return result(
                "click_modal",
                bool(closed),
                latency_ms=click_latency + close_latency,
                modal_opened=modal_is_new,
                modal_closed=bool(closed),
            )

        for name, fn in (
            ("type", type_check),
            ("focus", focus_check),
            ("set_checked_checkbox", checkbox_check),
            ("set_checked_radio", radio_check),
            ("expand", expand_check),
            ("select", select_check),
            ("scroll", scroll_check),
            ("menu_and_wait", menu_wait_check),
            ("click_modal", click_modal_check),
        ):
            nested_action(action_results, name, fn)
    finally:
        if surface:
            close_uia_surface(surface)
        close_owned_process(process)

    ok = bool(action_results) and all(item.get("ok") for item in action_results)
    exercised = sorted({item["name"] for item in action_results if item.get("ok")})
    return result("fixture_action_matrix", ok, actions=action_results, exercised=exercised)


def main() -> int:
    report: dict[str, Any] = {
        "platform": sys.platform,
        "privacy": {
            "user_documents": "not accessed",
            "browser": "not launched",
            "accounts": "not accessed",
            "filesystem_scope": str(SCRATCH_ROOT),
            "text": "all typed file and document content is invented",
        },
        "checks": [],
        "ok": False,
    }
    if sys.platform != "win32":
        report["checks"].append(result("platform", False, error="UIA live checks require Windows"))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 2

    latencies: list[float] = []
    opened_surfaces: list[str] = []
    core = None
    try:
        from grounder_tool.server.adapter import AdapterError
        from grounder_tool.server.core import GrounderCore
        from grounder_tool.server.uia import UIA_CAPABILITIES, UIA_CAPABILITY_NOTES, UIAutomationAdapter

        adapter = UIAutomationAdapter()
        core = GrounderCore(adapter)
        report["capabilities"] = dict(UIA_CAPABILITIES)
        report["capability_notes"] = dict(UIA_CAPABILITY_NOTES)
        report["supported_actions_expected"] = list(SUPPORTED_UIA_ACTIONS)

        def run(name: str, fn: Callable[[], dict[str, Any]]) -> None:
            progress(f"check start {name}")
            try:
                report["checks"].append(fn())
            except AdapterError as exc:
                report["checks"].append(result(name, False, error=exc.detail, code=exc.code))
            except Exception as exc:
                report["checks"].append(error_result(name, exc))
            progress(f"check end {name}")

        run("notepad_type_close_without_saving", lambda: check_notepad(core, adapter, latencies, opened_surfaces))
        run("explorer_details_collection_navigation", lambda: check_explorer(core, latencies, opened_surfaces))
        run("settings_toggles_readonly_navigation", lambda: check_settings(core, latencies, opened_surfaces))
        run("fixture_action_matrix", lambda: check_fixture(core, adapter, latencies, opened_surfaces))
    except Exception as exc:
        report["checks"].append(error_result("initialisation", exc))
    finally:
        for surface in dict.fromkeys(opened_surfaces):
            close_uia_surface(surface)
        if core is not None:
            try:
                core.close()
            except Exception:
                pass

    fixture_check = next((check for check in report["checks"] if check.get("name") == "fixture_action_matrix"), {})
    op_by_check = {
        "type": "type",
        "focus": "focus",
        "set_checked_checkbox": "set_checked",
        "set_checked_radio": "set_checked",
        "expand": "expand",
        "select": "select",
        "scroll": "scroll",
        "menu_and_wait": "menu",
        "click_modal": "click",
    }
    exercised_ops = sorted({
        op_by_check[str(item.get("name"))]
        for item in fixture_check.get("actions", [])
        if item.get("ok") and str(item.get("name")) in op_by_check
    })
    report["action_coverage"] = {
        "supported": list(SUPPORTED_UIA_ACTIONS),
        "exercised": exercised_ops,
        "missing": [op for op in SUPPORTED_UIA_ACTIONS if op not in exercised_ops],
        "wait_exercised": any(
            item.get("name") == "menu_and_wait" and item.get("ok") for item in fixture_check.get("actions", [])
        ),
    }
    report["latency_summary_ms"] = latency_summary(latencies)
    report["ok"] = bool(report["checks"]) and all(check.get("ok") for check in report["checks"])
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
