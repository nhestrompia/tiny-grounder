"""Honest set_checked/expand verification and phantom-toggle suppression."""

from __future__ import annotations


def _verify(spec, readback):
    from grounder_tool.server.core import GrounderCore
    data = {"status": "settled"}
    GrounderCore._apply_state_verification(data, spec, readback)
    return data


def test_contradicted_set_checked_is_not_applied():
    data = _verify({"op": "set_checked", "checked": True}, {"checked": False})
    assert data["status"] == "not_applied"
    assert data["changed"] is False
    assert data["observed"] == {"checked": False}
    assert "not a real toggle" in data["warning"]


def test_applied_set_checked_stays_settled():
    data = _verify({"op": "set_checked", "checked": True}, {"checked": True})
    assert data["status"] == "settled"
    assert "warning" not in data


def test_unverifiable_state_is_not_flagged():
    # a target exposing no toggle state at all must not be misreported as failure
    data = _verify({"op": "set_checked", "checked": True}, {"enabled": True})
    assert data["status"] == "settled"


def test_expand_contradiction_flagged():
    data = _verify({"op": "expand", "expanded": True}, {"expanded": False})
    assert data["status"] == "not_applied"


def test_other_ops_untouched():
    data = _verify({"op": "click"}, {"checked": False})
    assert data["status"] == "settled"


def test_post_state_controls_skip_treeitem_phantoms():
    import sys
    sys.path.insert(0, ".")
    from grounder.records import Element, Page
    from grounder_tool.server.snapshot import desktop_post_state

    class FakeState:
        id = "uia-1"
        revision = 1
        adapter = "uia"

    elements = [
        Element(1, "treeitem", "Interface", node_id="n1", checked=False),
        Element(2, "checkbox", "Show playlist tree", node_id="n2", checked=True),
    ]
    page = Page("uia", "", "windows", "Preferences", [800, 600], [800, 600], elements)
    post = desktop_post_state(FakeState(), page)
    labels = [entry["label"] for entry in post.get("controls") or []]
    assert "Show playlist tree" in labels
    assert "Interface" not in labels


def test_action_readback_callable_through_instance():
    # regression: _action_readback was defined without self/@staticmethod, so every desktop act
    # receipt raised TypeError (arity mismatch) and the whole receipt collapsed to internal_error
    from grounder_tool.server.core import GrounderCore
    core = GrounderCore.__new__(GrounderCore)
    out = core._action_readback(None, None, None, None, True)
    assert out == {}
