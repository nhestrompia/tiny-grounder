"""Post-state delta slimming: unchanged rows/controls drop out of repeated act receipts."""

from __future__ import annotations


def _core():
    from grounder_tool.server.core import GrounderCore
    return GrounderCore.__new__(GrounderCore)


def test_unchanged_rows_collapse_to_marker():
    core = _core()
    post = {
        "title": "Services", "focused": "list",
        "collections": [{"name": "Services · table 1", "rows": [{"label": "A", "ref": "r3:uia-haaa"}, {"label": "B", "ref": "r3:uia-hbbb"}], "more": 200}],
    }
    core._last_post_state_obj = {"uia-1": post}
    # same rows at a new revision: refs churn prefix only
    post2 = {
        "title": "Services", "focused": "other",
        "collections": [{"name": "Services · table 1", "rows": [{"label": "A", "ref": "r4:uia-haaa"}, {"label": "B", "ref": "r4:uia-hbbb"}], "more": 200}],
    }
    slim = core._slim_post_state_deltas("uia-1", {k: (list(v) if isinstance(v, list) else v) for k, v in post2.items()})
    slim = core._slim_post_state_deltas("uia-1", {**post2, "collections": [dict(c) for c in post2["collections"]]})
    assert slim["collections"][0]["rows"] == "unchanged"
    assert slim["focused"] == "other"


def test_changed_rows_stay_full():
    core = _core()
    post = {"collections": [{"name": "c", "rows": [{"label": "A", "ref": "r3:uia-haaa"}]}]}
    core._last_post_state_obj = {"uia-1": post}
    post2 = {"collections": [{"name": "c", "rows": [{"label": "A", "ref": "r4:uia-haaa"}, {"label": "C", "ref": "r4:uia-hccc"}]}]}
    slim = core._slim_post_state_deltas("uia-1", {**post2, "collections": [dict(c) for c in post2["collections"]]})
    assert isinstance(slim["collections"][0]["rows"], list)


def test_backing_loss_is_a_change():
    # a row that loses its backing ref (scrolled offscreen) must re-emit: label-only rows are not clickable
    core = _core()
    post = {"collections": [{"name": "c", "rows": [{"label": "A", "ref": "r3:uia-haaa"}]}]}
    core._last_post_state_obj = {"uia-1": post}
    post2 = {"collections": [{"name": "c", "rows": ["A"]}]}
    slim = core._slim_post_state_deltas("uia-1", {**post2, "collections": [dict(c) for c in post2["collections"]]})
    assert isinstance(slim["collections"][0]["rows"], list)


def test_controls_collapse_when_identical():
    core = _core()
    controls = [{"label": "Enable", "checked": True}]
    core._last_post_state_obj = {"uia-1": {"controls": controls}}
    post2 = {"controls": [dict(c) for c in controls]}
    slim = core._slim_post_state_deltas("uia-1", post2)
    assert slim["controls"] == "unchanged"
