from __future__ import annotations

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.receipts import compact_act_receipt, compact_desktop_error
from grounder_tool.server.snapshot_first import DEFAULT_AX_SNAPSHOT_BUDGET, DEFAULT_UIA_SNAPSHOT_BUDGET


class _Adapter:
    def __init__(self, name: str):
        self.name = name
        self.capabilities = {}

    def extract(self, surface):
        raise AssertionError("not used")


def test_snapshot_default_budgets_keep_ax_and_uia_contracts():
    assert DEFAULT_AX_SNAPSHOT_BUDGET == 1200
    assert DEFAULT_UIA_SNAPSHOT_BUDGET == 600


def test_compact_receipt_keeps_uia_diagnostics_and_omits_them_for_ax():
    data = {
        "status": "settled",
        "action": "click",
        "confirmed": ["state confirmed: Save (button)"],
        "no_progress": {"count": 2},
        "post_state": {"controls": [{"label": "Other", "checked": False}]},
    }
    ax = compact_act_receipt(data, desktop=True, uia=False)
    uia = compact_act_receipt(data, desktop=True, uia=True)
    assert "confirmed" not in ax and "no_progress" not in ax and "handles" not in ax
    assert uia["confirmed"] == data["confirmed"]
    assert uia["no_progress"] == data["no_progress"]
    assert uia["handles"]["controls"] == data["post_state"]["controls"]


def test_desktop_error_compaction_keeps_uia_recovery_only():
    error = {
        "code": "invalid_argument",
        "detail": "bad action",
        "corrected_call": {"tool": "act", "arguments": {"action": {"op": "click"}}},
        "recovery": {"action": "retry", "corrected_call": {"tool": "act"}},
    }
    assert "corrected_call" not in compact_desktop_error(error, uia=False)
    assert compact_desktop_error(error, uia=True)["corrected_call"] == error["corrected_call"]


def test_ax_error_valid_operations_drop_windows_ops_but_uia_keeps_them():
    options = {"operations": ["click", "copy_files", "move_files", "type"]}
    ax = GrounderCore(_Adapter("ax"))._error_envelope(
        "", ServerError("invalid_argument", "bad action", {"valid_options": options}), tool="act", arguments={},
    )["error"]
    uia = GrounderCore(_Adapter("uia"))._error_envelope(
        "", ServerError("invalid_argument", "bad action", {"valid_options": options}), tool="act", arguments={},
    )["error"]
    assert ax["valid_options"]["operations"] == [
        "adjust", "back", "click", "click_at", "context_menu", "drag", "expand", "fill",
        "focus", "hover", "key", "menu", "scroll", "select", "select_option", "set_checked", "type",
    ]
    assert ax["recovery"]["valid_options"]["operations"] == ax["valid_options"]["operations"]
    assert {"copy_files", "move_files"} <= set(uia["valid_options"]["operations"])
