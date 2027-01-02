"""Offline Explorer identity, virtualized paging and hardware modifier effects."""
from types import SimpleNamespace
import ctypes

import pytest

from grounder.extract.explorer_identity import NameInventory, RowIndex, row_signature
from grounder.extract.uia import _direct_rows, _join_realized_row_actions
from grounder_tool.server import uia
from grounder_tool.server.adapter import AdapterError


def row(name, semantic=None, path=None):
    node = {"control_type": "DataItem", "name": name}
    if semantic:
        node["semantic_name"] = semantic
    if path:
        node["shell_path"] = path
    return node


@pytest.mark.parametrize("nodes,query,known,expected", [
    ([row("alpha", "alpha.log"), row("alpha", "alpha.txt")], "alpha.txt", [], 1),
    ([row("alpha", "alpha.log")], "alpha.txt", ["alpha.txt"], None),
    ([row("alpha", path=r"C:\files\alpha.log")], "alpha.txt", ["alpha.txt"], None),
    ([row("alpha", "alpha.txt", r"C:\files\alpha.log")], "alpha.txt", [], None),
    ([row("alpha")], "alpha.txt", [], None),
    ([row("alpha")], "alpha.txt", ["alpha.txt"], 0),
    ([row("alpha")], "alpha.txt", ["alpha.txt", "alpha.log"], None),
    ([row("alpha"), row("alpha")], "alpha.txt", ["alpha.txt"], None),
    ([row("alpha.txt"), row("alpha.txt")], "alpha.txt", [], None),
    ([row("ALPHA", "Alpha.TXT")], "alpha.txt", [], 0),
])
def test_identity_matching(nodes, query, known, expected):
    assert RowIndex(nodes).match(query, NameInventory(known)) == expected


def test_join_never_shares_actions_between_same_stem_files():
    columns = [{"id": "name", "label": "Name"}]
    realized = [row("alpha")]
    rows = _direct_rows({"rows": [["alpha.txt"], ["alpha.log"]]}, columns)
    _join_realized_row_actions({"children": realized}, rows, {id(realized[0]): 1})
    assert [r.actions for r in rows] == [[], []]
    realized = [row("alpha", "alpha.log"), row("alpha", "alpha.txt")]
    _join_realized_row_actions({"children": realized}, rows, {id(n): i for i, n in enumerate(realized)})
    assert all(r.actions for r in rows)
    assert rows[0].actions != rows[1].actions


def test_unique_hidden_join_remains_actionable():
    node = row("alpha")
    rows = _direct_rows({"rows": [["alpha.txt"]]}, [{"id": "name", "label": "Name"}])
    _join_realized_row_actions({"children": [node]}, rows, {id(node): 1})
    assert rows[0].actions


def harness(monkeypatch, pages):
    adapter = object.__new__(uia.UIAutomationAdapter)
    state = {"page": 0}
    events = []
    adapter._last_uia_elements = {}

    def snapshot(canonical):
        events.append("snapshot")
        adapter._last_uia_elements[canonical] = {
            f"row-{i}": (None, node) for i, node in enumerate(pages[state["page"]])
        }
        return SimpleNamespace(title="destination")

    def scroll(window, anchor, action):
        events.append(action["direction"])
        state["page"] = min(len(pages) - 1, state["page"] + 1) if action["direction"] == "down" else 0

    def locate(window, node_id, **kwargs):
        events.append(("locate", node_id))
        return uia.LocatedControl(SimpleNamespace(node_id=node_id), dict(kwargs["cached_elements"][node_id][1]))

    adapter.snapshot = snapshot
    monkeypatch.setattr(uia, "_window_handle", lambda _: 7)
    monkeypatch.setattr(uia, "_explorer_local_transfer_path", lambda _: True)

    def presence(paths):
        if len(paths) == 1:
            return {uia.normalize(paths[0]): True}
        arrived = any(node.get("shell_path") == r"C:\files\destination\alpha.txt"
                      for page in pages for node in page)
        return {uia.normalize(path): (not arrived if i < len(paths) // 2 else arrived)
                for i, path in enumerate(paths)}

    monkeypatch.setattr(uia, "_explorer_transfer_presence", presence)
    monkeypatch.setattr(uia, "os", SimpleNamespace(path=SimpleNamespace(isdir=lambda path: path == r"C:\files\destination")))
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    monkeypatch.setattr(uia, "explorer_shell_items", lambda _: [])
    selections = iter([r"C:\files\alpha.txt", r"C:\files\destination"])

    def transfer_view(handle, selection=False):
        if not selection:
            return r"C:\files\destination", []
        return r"C:\files", [next(selections)]

    monkeypatch.setattr(uia, "_explorer_transfer_view", transfer_view)
    monkeypatch.setattr(uia, "_perform_uia_scroll", scroll)
    monkeypatch.setattr(uia, "locate_uia_control", locate)
    monkeypatch.setattr(uia, "_input_click_control", lambda control, _: events.append(("click", control.node_id)) or {})
    monkeypatch.setattr(uia.time, "sleep", lambda seconds: events.append(("sleep", seconds)))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(
        keybd_event=lambda key, scan, flags, extra: events.append(("ctrl", flags)))), raising=False)
    return adapter, state, events


def test_fresh_full_identities_skip_scroll_and_scan_sleeps(monkeypatch):
    adapter, _, events = harness(monkeypatch, [[row("alpha", "alpha.log"), row("alpha", "alpha.txt")]])
    receipt = adapter._select_files_by_name(None, "s", ["alpha.txt"])
    assert receipt["selected"] == ["alpha.txt"] and not receipt["missing"]
    assert ("click", "row-1") in events and ("click", "row-0") not in events
    assert events.count("snapshot") == 1
    assert "up" not in events and "down" not in events
    assert ("sleep", .4) not in events and ("sleep", .45) not in events


@pytest.mark.parametrize("operation", ["select", "find"])
def test_recycled_ids_do_not_hide_the_new_page(monkeypatch, operation):
    adapter, _, events = harness(monkeypatch, [[row("other", "other.txt")], [row("alpha", "alpha.txt")]])
    if operation == "select":
        result = adapter._select_files_by_name(None, "s", ["alpha.txt"])
        assert result["selected"] == ["alpha.txt"]
    else:
        assert adapter._find_row_with_paging(None, "s", "alpha.txt")[0] == "row-0"
    assert events.count("down") == 1


@pytest.mark.parametrize("failure", ["third-row", "scroll", "snapshot"])
def test_ctrl_released_after_later_failure(monkeypatch, failure):
    nodes = [row(name, name) for name in ["one.txt", "two.txt", "three.txt"]]
    adapter, _, events = harness(monkeypatch, [nodes])
    original_locate = uia.locate_uia_control
    if failure == "third-row":
        def locate(window, node_id, **kwargs):
            if node_id == "row-2":
                raise AdapterError("stale_ref", "stale third row")
            return original_locate(window, node_id, **kwargs)
        monkeypatch.setattr(uia, "locate_uia_control", locate)
        with pytest.raises(AdapterError):
            adapter._select_files_by_name(None, "s", ["one.txt", "two.txt", "three.txt"])
    else:
        adapter._scroll_list_to_top = lambda *args: None
        if failure == "scroll":
            monkeypatch.setattr(uia, "_perform_uia_scroll", lambda *args: (_ for _ in ()).throw(RuntimeError("scroll")))
        else:
            snapshot = adapter.snapshot
            def fail_snapshot(canonical):
                if "down" in events:
                    raise RuntimeError("snapshot")
                return snapshot(canonical)
            adapter.snapshot = fail_snapshot
        result = adapter._select_files_by_name(None, "s", ["one.txt", "two.txt", "missing.txt"])
        assert result["missing"] == ["missing.txt"]
    assert [e for e in events if isinstance(e, tuple) and e[0] == "ctrl"] == [("ctrl", 0), ("ctrl", 2)]


def test_top_scan_compares_ordered_content_not_recycled_ids(monkeypatch):
    adapter, state, events = harness(monkeypatch, [[row("first")], [row("middle")], [row("last")]])
    state["page"] = 2
    adapter.snapshot("s")
    def scroll(window, anchor, action):
        events.append("up")
        state["page"] = max(0, state["page"] - 1)
    monkeypatch.setattr(uia, "_perform_uia_scroll", scroll)
    adapter._scroll_list_to_top(None, "s")
    assert state["page"] == 0 and events.count("up") == 3
    assert row_signature([("same", row("a")), ("same2", row("b"))]) != row_signature([("same2", row("b")), ("same", row("a"))])


def test_paste_verification_rejects_conflicting_semantic_identity(monkeypatch):
    adapter, _, events = harness(monkeypatch, [[row("alpha", "alpha.log")]])
    adapter._select_files_by_name = lambda *args: {"selected": ["alpha.txt"], "missing": []}
    adapter._find_row_with_paging = lambda *args: ("row-0", {"row-0": (None, row("destination", "destination", r"C:\files\destination"))})
    monkeypatch.setattr(uia, "_send_key_sequence", lambda window, keys: events.append(("keys", keys)))
    ticks = iter(range(100))
    monkeypatch.setattr(uia.time, "monotonic", lambda: next(ticks))
    result = adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", False)
    assert result["verified"] == [] and result["unverified"] == ["alpha.txt"]
    assert ("keys", "^v") in events


def test_fresh_snapshot_replaces_a_stale_exact_identity(monkeypatch):
    adapter, _, events = harness(monkeypatch, [[row("alpha", "alpha.log")]])
    adapter._last_uia_elements["s"] = {"old": (None, row("alpha", "alpha.txt"))}
    result = adapter._select_files_by_name(None, "s", ["alpha.txt"])
    assert result["missing"] == ["alpha.txt"] and not result["selected"]
    assert not [e for e in events if isinstance(e, tuple) and e[0] == "click"]
    assert events[0] == "snapshot" and "up" in events


@pytest.mark.parametrize("known,selected", [(["alpha.txt"], True), (["alpha.txt", "alpha.log"], False), ([], False)])
def test_selection_requires_inventory_proof_for_hidden_extension(monkeypatch, known, selected):
    adapter, _, events = harness(monkeypatch, [[row("alpha")]])
    monkeypatch.setattr(uia, "explorer_shell_items", lambda _: [(name, name, name) for name in known])
    result = adapter._select_files_by_name(None, "s", ["alpha.txt"])
    assert result["selected"] == (["alpha.txt"] if selected else [])
    assert result["missing"] == ([] if selected else ["alpha.txt"])
    assert bool([e for e in events if isinstance(e, tuple) and e[0] == "click"]) is selected
    assert "up" in events  # An unconfirmed display stem never justifies skipping normalization.


def test_fast_path_requires_all_requested_identities(monkeypatch):
    adapter, _, events = harness(monkeypatch, [[row("alpha", "alpha.txt")]])
    result = adapter._select_files_by_name(None, "s", ["alpha.txt", "missing.txt"])
    assert result["missing"] == ["missing.txt"] and "up" in events


def test_authoritative_rows_skip_paging_but_recheck_identity_before_input(monkeypatch):
    lookup = uia.locate_uia_control
    adapter, _, events = harness(monkeypatch, [[row("alpha", path=r"C:\files\alpha.txt")]])
    monkeypatch.setattr(uia, "locate_uia_control", lookup)
    monkeypatch.setattr(uia, "shallow_current_uia_element", lambda element: row("alpha"))
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda element: SimpleNamespace(node_id="row-0"))

    def listing(_):
        events.append("inventory")
        return [("alpha.txt", "alpha.txt", r"C:\files\alpha.txt")]

    monkeypatch.setattr(uia, "explorer_shell_items", listing)
    adapter._scroll_list_to_top = lambda *args: pytest.fail("realized rows should not require paging")
    assert adapter._select_files_by_name(None, "s", ["alpha.txt"])["selected"] == ["alpha.txt"]
    assert adapter._find_row_with_paging(None, "s", "alpha.txt")[0] == "row-0"
    assert [event for event in events if event in ("snapshot", "inventory", ("click", "row-0"))] == [
        "snapshot", "inventory", ("click", "row-0"), "snapshot",
    ]


@pytest.mark.parametrize("names,query", [(["alpha.txt"], "alpha"), (["alpha", "alpha.txt"], "alpha"),
                                         (["alpha.txt", "alpha.txt.log"], "alpha.txt")])
def test_inventory_does_not_prove_an_ambiguous_exact_display(names, query):
    assert RowIndex([row(query)]).match(query, NameInventory(names)) is None


@pytest.mark.parametrize("known,expected", [(["alpha.txt"], []), (["alpha.txt", "alpha.log"], [])])
def test_paste_hidden_extension_inventory_alone_cannot_prove_arrival(monkeypatch, known, expected):
    adapter, _, _ = harness(monkeypatch, [[row("alpha")]])
    adapter._select_files_by_name = lambda *args: {"selected": ["alpha.txt"], "missing": []}
    adapter._find_row_with_paging = lambda *args: ("row-0", {"row-0": (None, row("destination", "destination", r"C:\files\destination"))})
    monkeypatch.setattr(uia, "explorer_shell_items", lambda _: [(name, name, name) for name in known])
    monkeypatch.setattr(uia, "_send_key_sequence", lambda *args: None)
    ticks = iter(range(100))
    monkeypatch.setattr(uia.time, "monotonic", lambda: next(ticks))
    result = adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", True)
    assert result["verified"] == expected
    assert result.get("unverified", []) == ([] if expected else ["alpha.txt"])


def test_selection_pattern_remains_preferred_without_pointer_or_ctrl(monkeypatch):
    adapter, _, events = harness(monkeypatch, [[row("one", "one.txt"), row("two", "two.txt")]])
    def locate(window, node_id, **kwargs):
        pattern = SimpleNamespace(Select=lambda: events.append("select"),
                                  AddToSelection=lambda: events.append("add"), CurrentIsSelected=True)
        return uia.LocatedControl(SimpleNamespace(iface_selection_item=pattern), dict(kwargs["cached_elements"][node_id][1]))
    monkeypatch.setattr(uia, "locate_uia_control", locate)
    assert adapter._select_files_by_name(None, "s", ["one.txt", "two.txt"])["selected"] == ["one.txt", "two.txt"]
    assert "select" in events and "add" in events
    assert not [e for e in events if isinstance(e, tuple) and e[0] in {"ctrl", "click"}]


@pytest.mark.parametrize("names,display,expected", [
    (["alpha.txt"], "alpha", "alpha.txt"),
    (["alpha.txt"], "alpha.txt", "alpha.txt"),
    (["alpha.txt", "alpha.log"], "alpha", None),
    (["alpha", "alpha.log"], "alpha", None),
    (["a  b.txt"], "a b", None),
    (["a  b.txt"], "a  b", "a  b.txt"),
    (["ß.txt"], "ss", None),
])
def test_filesystem_enumeration_is_joined_by_unique_name_only(names, display, expected):
    node = dict(row(display), automation_id="0")
    items = [(name, name, "C:\\folder\\" + name) for name in names]
    uia.augment_explorer_shell_item_names({"children": [node]}, items)
    assert node.get("shell_path") == ("C:\\folder\\" + expected if expected else None)
    if expected:
        assert RowIndex([node]).match(expected) == 0


def test_repeated_filenames_are_rejected_before_toggling_selection(monkeypatch):
    adapter, _, events = harness(monkeypatch, [[row("alpha", "alpha.txt")]])
    with pytest.raises(AdapterError, match="distinct"):
        adapter._select_files_by_name(None, "s", ["alpha.txt", "ALPHA.TXT"])
    assert not events


@pytest.mark.parametrize("operation", ["select", "copy", "move"])
@pytest.mark.parametrize("pattern", [False, True])
def test_real_lookup_cannot_relabel_recycled_row_and_send_input(monkeypatch, operation, pattern):
    lookup = uia.locate_uia_control
    adapter, _, events = harness(monkeypatch, [[row("alpha", "alpha.txt", r"C:\files\alpha.txt")]])
    monkeypatch.setattr(uia, "locate_uia_control", lookup)
    monkeypatch.setattr(uia, "shallow_current_uia_element", lambda element: row("beta"))
    control = SimpleNamespace(node_id="row-0")
    if pattern:
        control.iface_selection_item = SimpleNamespace(Select=lambda: events.append("select"), CurrentIsSelected=True)
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda element: control)
    monkeypatch.setattr(uia, "_send_key_sequence", lambda *args: events.append("keys"))
    with pytest.raises(AdapterError) as err:
        if operation == "select":
            adapter._select_files_by_name(None, "s", ["alpha.txt"])
        else:
            adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "dest", operation == "move")
    assert err.value.code == "stale_ref"
    assert events == ["snapshot"]


@pytest.mark.parametrize("operation", ["select", "find"])
def test_hidden_extension_inventory_expires_on_next_page(monkeypatch, operation):
    adapter, state, events = harness(monkeypatch, [[row("other")], [row("alpha")]])

    def listing(_):
        names = ["alpha.txt", "alpha.log"] if state["page"] else ["alpha.txt"]
        return [(name, name, name) for name in names]

    monkeypatch.setattr(uia, "explorer_shell_items", listing)
    if operation == "select":
        result = adapter._select_files_by_name(None, "s", ["alpha.txt"])
        assert result["missing"] == ["alpha.txt"]
    else:
        assert adapter._find_row_with_paging(None, "s", "alpha.txt") is None
    assert "down" in events
    assert not [e for e in events if isinstance(e, tuple) and e[0] == "click"]


@pytest.mark.parametrize("listing,valid", [
    ([("alpha.txt", "alpha.txt", r"C:\files\alpha.txt")], True),
    ([("alpha.txt", "alpha.txt", r"C:\other\alpha.txt")], False),
    ([("alpha.txt", "alpha.txt", r"C:\files\alpha.txt"), ("alpha.log", "alpha.log", r"C:\files\alpha.log")], False),
    ([], False),
])
def test_recycled_row_with_same_label_requires_fresh_shell_proof(monkeypatch, listing, valid):
    lookup = uia.locate_uia_control
    adapter, _, events = harness(monkeypatch, [[row("alpha", "alpha.txt", r"C:\files\alpha.txt")]])
    monkeypatch.setattr(uia, "locate_uia_control", lookup)
    monkeypatch.setattr(uia, "shallow_current_uia_element", lambda element: row("alpha"))
    monkeypatch.setattr(uia, "explorer_shell_items", lambda window: listing)
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda element: SimpleNamespace(node_id="row-0"))
    if valid:
        assert adapter._select_files_by_name(None, "s", ["alpha.txt"])["selected"] == ["alpha.txt"]
    else:
        with pytest.raises(AdapterError) as err:
            adapter._select_files_by_name(None, "s", ["alpha.txt"])
        assert err.value.code == "stale_ref"
    assert (("click", "row-0") in events) is valid
    assert "up" not in events


def test_uncertain_pattern_dispatch_never_falls_back_to_click(monkeypatch):
    node = row("alpha", "alpha.txt")
    adapter, _, events = harness(monkeypatch, [[node]])

    def dispatch():
        events.append("select")
        raise TimeoutError()

    control = SimpleNamespace(iface_selection_item=SimpleNamespace(Select=dispatch))
    monkeypatch.setattr(uia, "locate_uia_control", lambda *a, **k: uia.LocatedControl(control, node))
    with pytest.raises(AdapterError, match="unknown"):
        adapter._select_files_by_name(None, "s", ["alpha.txt"])
    assert events == ["snapshot", "select"]


@pytest.mark.parametrize("failure,expected", [
    ("selection", []), ("no_view", []), ("other_parent", ["^x"]),
    ("no_arrival", ["^x", "{ENTER}"]), ("lost_focus", ["^x", "{ENTER}"]),
    ("ok", ["^x", "{ENTER}", "^v"]), ("stale", ["^x", "{ENTER}", "^v"]),
])
def test_transfer_requires_exact_selection_folder_and_foreground(monkeypatch, failure, expected):
    folder = r"C:\other\destination" if failure == "other_parent" else r"C:\files\destination"
    nodes = [row("alpha.txt", "alpha.txt", r"C:\files\alpha.txt"), row("destination", "destination", folder)]
    adapter, _, events = harness(monkeypatch, [nodes])
    keys = []

    def view(handle, selection=False):
        if failure == "no_view":
            return None
        if selection and keys:
            return r"C:\files", [folder]
        if selection:
            return r"C:\files", [r"C:\files\other.txt" if failure == "selection" else r"C:\files\alpha.txt"]
        return (r"C:\files\destination-old" if failure == "no_arrival" else folder), []

    monkeypatch.setattr(uia, "_explorer_transfer_view", view)
    def send(_, seq):
        keys.append(seq)
        if seq == "^v" and failure != "stale":
            nodes[0] = row("alpha.txt", "alpha.txt", r"C:\files\destination\alpha.txt")

    monkeypatch.setattr(uia, "_send_key_sequence", send)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 8 if failure == "lost_focus" and "{ENTER}" in keys else 7)
    ticks = iter(range(100))
    monkeypatch.setattr(uia.time, "monotonic", lambda: next(ticks))
    if failure == "stale":
        result = adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", True)
        assert not result["verified"] and result["unverified"] == ["alpha.txt"]
    elif failure == "ok":
        result = adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", True)
        assert result["verified"] == ["alpha.txt"]
        assert events.count("snapshot") == 2  # source and destination lookup; evidence needs no tree walk
    else:
        with pytest.raises(AdapterError) as err:
            adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", True)
        assert err.value.code in {"stale_ref", "action_failed", "unavailable"}
    assert keys == expected


def install_shell(monkeypatch, windows):
    import sys

    client = SimpleNamespace(Dispatch=lambda _: SimpleNamespace(Windows=windows))
    monkeypatch.setitem(sys.modules, "pythoncom", SimpleNamespace(CoInitialize=lambda: None))
    monkeypatch.setitem(sys.modules, "win32com", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "win32com.client", client)


@pytest.mark.parametrize("after_click,expected_keys", [
    ("wrong", ["^c"]), ("multiple", ["^c"]), ("empty", ["^c"]),
    ("changed_folder", ["^c"]), ("lost_view", ["^c"]), ("lost_focus", ["^c"]),
    ("opened", ["^c", "^v"]), ("immediate", ["^c", "{ENTER}", "^v"]),
    ("delayed", ["^c", "{ENTER}", "^v"]), ("second_tab", ["^c"]),
    ("delayed_open", ["^c", "^v"]), ("slow_arrival", ["^c", "{ENTER}", "^v"]),
])
def test_transfer_checks_destination_selection_before_enter(monkeypatch, after_click, expected_keys):
    """Run the production transfer and Shell binding together against a simulated Shell."""
    transfer_view = uia._explorer_transfer_view
    source, target = r"C:\files", r"C:\files\destination"
    original = r"C:\files\alpha.txt"
    nodes = [row("alpha.txt", "alpha.txt", original), row("destination", "destination", target)]
    adapter, _, events = harness(monkeypatch, [nodes])
    monkeypatch.setattr(uia, "_explorer_transfer_view", transfer_view)
    monkeypatch.setattr(uia.os.path, "isdir", lambda path: path in {source, target, r"C:\other"})
    keys, arrivals = [], []

    def folder_and_selection():
        if not keys:
            return source, [original]
        if "{ENTER}" in keys:
            arrivals.append(True)
            if after_click == "slow_arrival" and len(arrivals) <= 2:
                return source, [target]
            return target, []
        assert ("click", "row-1") in events
        settled = ("sleep", 0.25) in events
        if after_click == "opened" or (after_click == "delayed_open" and settled):
            return target, []
        if after_click == "changed_folder":
            return r"C:\other", [target]
        if after_click == "multiple":
            return source, [target, original]
        if after_click == "empty":
            return source, []
        if after_click == "wrong" or (after_click in {"delayed", "delayed_open"} and not settled):
            return source, [original]
        return source, [target]

    def windows():
        path, selected = folder_and_selection()
        folder = SimpleNamespace(Self=SimpleNamespace(Path=path))
        document = SimpleNamespace(Folder=folder, SelectedItems=lambda: [SimpleNamespace(Path=p) for p in selected])
        view = SimpleNamespace(HWND=7, Document=document)
        if keys and after_click == "lost_view":
            return []
        if keys and after_click == "second_tab":
            return [view, view]
        return [view]

    def send(_, key):
        keys.append(key)
        if key == "^v":
            nodes[0] = row("alpha.txt", "alpha.txt", target + r"\alpha.txt")

    install_shell(monkeypatch, windows)
    monkeypatch.setattr(uia, "_send_key_sequence", send)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 8 if keys and after_click == "lost_focus" else 7)
    if "^v" in expected_keys:
        result = adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", False)
        assert result["verified"] == ["alpha.txt"]
    else:
        with pytest.raises(AdapterError) as err:
            adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", False)
        assert err.value.code == {
            "lost_focus": "unavailable", "lost_view": "stale_ref", "changed_folder": "stale_ref", "second_tab": "stale_ref",
        }.get(after_click, "action_failed")
    assert keys == expected_keys
    delayed = after_click in {"delayed", "delayed_open", "wrong", "multiple", "empty"}
    assert events.count(("sleep", 0.25)) == int(delayed)
    assert events.count(("sleep", 0.1)) == (2 if after_click == "slow_arrival" else 0)


@pytest.mark.parametrize("view_count", [0, 1, 2])
def test_shell_transfer_binding_requires_one_view_and_fresh_selection(monkeypatch, view_count):
    selections = []
    items = [SimpleNamespace(Path=r"C:\source\alpha.txt")]

    def read_selection():
        selections.append("read")
        return items

    monkeypatch.setattr(uia, "_explorer_local_transfer_path", lambda _: True)
    monkeypatch.setattr(uia, "_explorer_transfer_presence", lambda paths: {uia.normalize(p): True for p in paths})
    document = SimpleNamespace(SelectedItems=read_selection, Folder=SimpleNamespace(Self=SimpleNamespace(Path=r"C:\source")))
    view = SimpleNamespace(HWND=7, Document=document)
    other = SimpleNamespace(HWND=8, Document=None)
    install_shell(monkeypatch, lambda: [other] + [view] * view_count)
    monkeypatch.setattr(uia.os.path, "isdir", lambda path: path == r"C:\source")
    if view_count != 1:
        assert uia._explorer_transfer_view(7, selection=True) is None
        assert not selections
    else:
        assert uia._explorer_transfer_view(7) == (r"C:\source", [])
        assert not selections
        assert uia._explorer_transfer_view(7, selection=True) == (r"C:\source", [items[0].Path])
        items.clear()
        assert uia._explorer_transfer_view(7, selection=True) == (r"C:\source", [])
        assert len(selections) == 2


@pytest.mark.parametrize("vanishes_after,expected_keys", [(0, []), (1, ["^c"]), (2, ["^c"])])
def test_regular_file_or_replaced_folder_is_never_opened(monkeypatch, vanishes_after, expected_keys):
    nodes = [row("alpha.txt", "alpha.txt", r"C:\files\alpha.txt"),
             row("launch.exe", "launch.exe", r"C:\files\launch.exe")]
    adapter, _, events = harness(monkeypatch, [nodes])
    checks = []

    def directory(path):
        checks.append(path)
        return len(checks) <= vanishes_after

    monkeypatch.setattr(uia.os.path, "isdir", directory)
    keys = []
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _, seq: keys.append(seq))
    with pytest.raises(AdapterError) as err:
        adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "launch.exe", False)
    assert err.value.code == ("invalid_argument" if not vanishes_after else "stale_ref")
    assert checks == [r"C:\files\launch.exe"] * (vanishes_after + 1)
    assert keys == expected_keys
    if not vanishes_after:
        assert ("click", "row-1") not in events


def test_large_direct_join_indexes_only_possible_matches_including_offscreen_collisions(monkeypatch):
    from grounder.extract import uia as extract

    seen = []

    class RecordingInventory(NameInventory):
        def __init__(self, names):
            seen.extend(names)
            super().__init__(names)

    monkeypatch.setattr(extract, "NameInventory", RecordingInventory)
    labels = ["first", "report.v1", "same", "full.txt"]
    realized = [row(label) for label in labels]
    names = ["first.txt", "report.v1.pdf", "same.log", "full.txt"]
    names.extend(f"irrelevant-{i}.txt" for i in range(5000))
    names.extend(["same.txt", "full.txt.log"])
    rows = _direct_rows({"rows": [[name] for name in names]}, [{"id": "name", "label": "Name"}])
    _join_realized_row_actions({"children": realized}, rows, {id(node): i for i, node in enumerate(realized)})
    assert seen == names[:4] + names[-2:]
    assert [r.cells[0].text for r in rows if r.actions] == ["first.txt", "report.v1.pdf"]
    seen.clear()
    _join_realized_row_actions({"children": []}, rows, {})
    assert not seen


def test_duplicate_direct_name_does_not_inherit_the_same_action_twice():
    node = row("name", "name.txt")
    rows = _direct_rows({"rows": [["name.txt"], ["NAME.TXT"]]}, [{"id": "name", "label": "Name"}])
    rows[0].actions = [10]
    _join_realized_row_actions({"children": [node]}, rows, {id(node): 1})
    assert [r.actions for r in rows] == [[10], []]


@pytest.mark.parametrize("order", ["one", "two", "reverse", "interrupted"])
def test_shell_tabs_cannot_cross_certify_a_hidden_filename(monkeypatch, order):
    """Use the production lookup, COM enumeration, item join and selection paths together."""
    import sys

    live_lookup, shell_items = uia.locate_uia_control, uia.explorer_shell_items
    transfer_view = uia._explorer_transfer_view
    node = row("alpha", "alpha.txt", r"C:\first\alpha.txt")
    adapter, _, events = harness(monkeypatch, [[node]])
    monkeypatch.setattr(uia, "locate_uia_control", live_lookup)
    monkeypatch.setattr(uia, "explorer_shell_items", shell_items)
    monkeypatch.setattr(uia, "_explorer_transfer_view", transfer_view)
    monkeypatch.setattr(uia, "shallow_current_uia_element", lambda element: row("alpha"))
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda element: SimpleNamespace(node_id="row-0"))
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(GetClassName=lambda handle: "CabinetWClass"))

    def shell_view(path):
        folder = SimpleNamespace(Self=SimpleNamespace(Path=path))
        return SimpleNamespace(HWND=7, Document=SimpleNamespace(Folder=folder))

    def windows():
        first, second = shell_view(r"C:\first"), shell_view(r"C:\second")
        yield second if order == "reverse" else first
        if order == "interrupted":
            raise RuntimeError("partial inventory")
        if order != "one":
            yield first if order == "reverse" else second

    install_shell(monkeypatch, windows)
    monkeypatch.setattr(uia.os.path, "isdir", lambda _: True)
    monkeypatch.setattr(uia.os, "listdir", lambda folder: ["alpha.txt" if folder == r"C:\first" else "alpha.log"], raising=False)
    monkeypatch.setattr(uia, "_filesystem_rows_for_folder", lambda folder: [[uia.os.listdir(folder)[0]]])
    if order == "one":
        assert uia.shell_folder_paths_by_hwnd() == {7: r"C:\first"}
        assert uia.explorer_shell_rows(7)["rows"] == [["alpha.txt"]]
        assert adapter._select_files_by_name(None, "s", ["alpha.txt"])["selected"] == ["alpha.txt"]
        assert ("click", "row-0") in events
    else:
        assert not uia.shell_folder_paths_by_hwnd()
        assert uia.explorer_shell_rows(7) is None
        assert uia.explorer_shell_items(None) == []
        assert uia._explorer_transfer_view(7) is None
        with pytest.raises(AdapterError) as err:
            adapter._select_files_by_name(None, "s", ["alpha.txt"])
        assert err.value.code == "stale_ref"
        assert events == ["snapshot"]


@pytest.mark.parametrize("label", ["alpha", "alpha.txt", "a.b", ".hidden", "ß", "a  b", "README"])
def test_single_shallow_row_preserves_all_full_tree_collisions(label):
    import copy

    # Compare one shallow live row with the full-tree join. A full name,
    # hidden extension, or unrelated filename with the same display may collide.
    for extra in ([], [label], [label + ".log"], ["elsewhere"], [label.upper() + ".TXT"]):
        names = [label + ".txt", "unrelated.bin", label + ".extra.txt", *extra]
        items = [(label if name == "elsewhere" else name, name, "C:\\files\\" + name) for name in names]
        live = row(label)
        tree_row = copy.deepcopy(live)
        expected = uia.augment_explorer_shell_item_names({"children": [tree_row]}, items)
        assert uia.augment_explorer_shell_item_names(live, items) == expected
        assert live == tree_row


@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("case", ["noop", "collision", "delayed", "unavailable", "lost_evidence", "source_remains", "wrong_folder", "immediate", "late_collision", "source_lost"])
def test_transfer_requires_observed_arrival_and_move_disappearance(monkeypatch, move, case):
    adapter, _, events = harness(monkeypatch, [[row("alpha.txt", "alpha.txt")]])
    adapter._select_files_by_name = lambda *a: {"selected": ["alpha.txt"], "missing": []}
    adapter._find_row_with_paging = lambda *a: ("dest", {"dest": (None, row(
        "destination", "destination", r"C:\files\destination"))})
    keys, polls = [], []

    def send(_, key):
        keys.append(key)

    def evidence(paths):
        pasted = "^v" in keys
        if case == "unavailable" or (case == "lost_evidence" and pasted):
            return None
        if pasted:
            polls.append(True)
        arrived = (case == "collision" or (case == "late_collision" and bool(keys))
                   or (pasted and case in {"immediate", "source_remains", "wrong_folder"})
                   or (pasted and case == "delayed" and len(polls) >= 3))
        source_present = not (arrived and move and case != "source_remains" or case == "source_lost" and keys)
        return {uia.normalize(paths[0]): source_present, uia.normalize(paths[1]): arrived}

    original_view = uia._explorer_transfer_view
    def view(handle, selection=False):
        if "^v" in keys and case == "wrong_folder":
            return r"C:\other\destination", []
        return original_view(handle, selection=selection)

    monkeypatch.setattr(uia, "_explorer_transfer_presence", evidence)
    monkeypatch.setattr(uia, "_explorer_transfer_view", view)
    monkeypatch.setattr(uia, "_send_key_sequence", send)
    monkeypatch.setattr(uia.time, "monotonic", lambda: 0)  # iteration cap also bounds stalled clocks
    if case in {"collision", "unavailable", "late_collision", "source_lost"}:
        with pytest.raises(AdapterError, match="refused"):
            adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", move)
        assert "^v" not in keys
        if case not in {"late_collision", "source_lost"}:
            assert not keys
    else:
        result = adapter._transfer_files_to_folder(None, "s", ["alpha.txt"], "destination", move)
        success = case in {"delayed", "immediate"} or (case == "source_remains" and not move)
        assert result["verified"] == result["transferred"] == (["alpha.txt"] if success else [])
        if not success:
            assert result["unverified"] == ["alpha.txt"]
        assert len(polls) <= 13
        waits = events.count(("sleep", 0.5))
        if case == "delayed":
            assert waits == 2 and len(polls) == 3
        elif case in {"immediate", "lost_evidence", "wrong_folder"}:
            assert waits == 0
        elif case == "noop" or (case == "source_remains" and move):
            assert waits == 12
    assert "snapshot" not in events


@pytest.mark.parametrize("blocked", ["unc", "mapped", "junction", "symlink", "denied"])
def test_transfer_presence_never_treats_unavailable_or_remote_as_absent(monkeypatch, blocked):
    import stat

    monkeypatch.setattr(uia, "_explorer_local_transfer_path", lambda path: blocked not in {"unc", "mapped"})
    calls = []
    def lstat(path):
        calls.append(path)
        if blocked == "denied":
            raise PermissionError(path)
        return SimpleNamespace(st_mode=stat.S_IFLNK if blocked == "symlink" else stat.S_IFDIR,
                               st_file_attributes=0x400 if blocked == "junction" else 0)

    monkeypatch.setattr(uia.os, "lstat", lstat, raising=False)
    assert uia._explorer_transfer_presence([r"C:\junction\destination\alpha.txt"]) is None
    assert len(calls) == (0 if blocked in {"unc", "mapped"} else 1)


def test_transfer_presence_fresh_exact_paths_and_missing_leaf(monkeypatch):
    import stat

    monkeypatch.setattr(uia, "_explorer_local_transfer_path", lambda path: True)
    calls = []
    present = set()
    def lstat(path):
        calls.append(path)
        if path.endswith("alpha.txt") and path not in present:
            raise FileNotFoundError(path)
        return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0)

    monkeypatch.setattr(uia.os, "lstat", lstat, raising=False)
    path = r"C:\files\destination\alpha.txt"
    assert uia._explorer_transfer_presence([path]) == {uia.normalize(path): False}
    present.add(path)
    assert uia._explorer_transfer_presence([path]) == {uia.normalize(path): True}
    assert calls.count(path) == 2


@pytest.mark.parametrize("path,drive_type,expected", [
    (r"C:\files", 3, True), (r"Z:\files", 4, False),
    (r"\\host\share\files", 3, False), ("shell:Downloads", 3, False),
])
def test_local_transfer_drive_gate(monkeypatch, path, drive_type, expected):
    calls = []
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(
        GetDriveTypeW=lambda root: calls.append(root) or drive_type)), raising=False)
    assert uia._explorer_local_transfer_path(path) is expected
    assert bool(calls) is (len(path) > 2 and path[1] == ":")


def test_transfer_view_rejects_remote_before_any_directory_probe(monkeypatch):
    view = SimpleNamespace(Document=SimpleNamespace(Folder=SimpleNamespace(
        Self=SimpleNamespace(Path=r"\\server\share\folder"))))
    monkeypatch.setattr(uia, "_unique_shell_views", lambda: {7: view})
    monkeypatch.setattr(uia.os.path, "isdir", lambda path: pytest.fail("remote isdir must not run"))
    monkeypatch.setattr(uia.os, "lstat", lambda path: pytest.fail("remote lstat must not run"))
    assert uia._explorer_transfer_view(7) is None


def test_shell_folder_does_not_probe_an_unvalidated_second_path(monkeypatch):
    observed = []
    paths = iter([r"C:\source", r"\\other\folder"])

    class Folder:
        @property
        def Path(self):
            return next(paths)

    view = SimpleNamespace(Document=SimpleNamespace(Folder=SimpleNamespace(Self=Folder())))
    monkeypatch.setattr(uia, "_unique_shell_views", lambda: {7: view})
    monkeypatch.setattr(uia, "_explorer_transfer_presence", lambda paths: {uia.normalize(p): True for p in paths})
    monkeypatch.setattr(uia.os.path, "isdir", lambda path: observed.append(path) or True)
    assert uia._explorer_transfer_view(7) == (r"C:\source", [])
    assert observed == [r"C:\source"]


@pytest.mark.parametrize("name", ["file.txt:stream", "file.txt.", "file.txt ", "..", r"..\other"])
def test_transfer_refuses_windows_path_aliases_before_selection(name):
    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._select_files_by_name = lambda *_: pytest.fail("unexpected selection")
    with pytest.raises(AdapterError) as error:
        adapter._transfer_files_to_folder(None, "s", [name], "folder", False)
    assert error.value.code == "invalid_argument"
