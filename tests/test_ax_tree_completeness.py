"""AX dump completeness must reach the public exact-label action path."""
import json

import pytest

from grounder.extract.ax import page_from_dump
from tests.test_server_desktop import FIXTURES, _cached_ax_core


@pytest.mark.parametrize("marker", [None, False, True])
def test_dump_completeness_controls_exact_label_action(marker):
    raw = json.loads((FIXTURES / "table_headers.json").read_text())
    if marker is not None:
        raw["_grounder_partial_tree"] = marker
    core, adapter, _, _, _, calls = _cached_ax_core()
    adapter.dumper = lambda **_: page_from_dump(raw, "ax-fixture", "fixture")
    try:
        result = core.act({"op": "click", "exact_label": "Open"})
        if marker is True:
            assert result["error"]["code"] == "unavailable"
            assert not calls
        else:
            assert "error" not in result
            assert len(calls) == 1
    finally:
        core.close()
