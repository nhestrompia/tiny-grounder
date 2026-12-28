from __future__ import annotations

import json
import asyncio
from pathlib import Path

from mcp import types
from mcp.server.fastmcp import FastMCP

from demo.macapps.proxy import BenchLog, DesktopProxy, volume
from grounder_tool.server.mcp_app import _format_tool_result
from grounder_tool.server.uia_text_blocks import compact_uia_text_blocks, parse_control_line


def _envelope(kind: str, data: dict) -> dict:
    return {"surface": "uia-12", "revision": 4, "kind": kind, "data": data}


def _sections(block: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    name = None
    for line in block.splitlines():
        if not line:
            continue
        if line.endswith(":") and " | " not in line:
            name = line[:-1]
            sections[name] = []
        elif name is not None:
            sections[name].append(line)
    return sections


def _split_pipe(line: str) -> list[str]:
    parts = []
    start = 0
    quoted = escaped = False
    depth = 0
    index = 0
    while index < len(line):
        char = line[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
        elif depth == 0 and line.startswith(" | ", index):
            parts.append(line[start:index])
            index += 2
            start = index + 1
        index += 1
    parts.append(line[start:])
    return parts


def _parse_row(line: str) -> list[dict]:
    parts = _split_pipe(line)
    parsed = [parse_control_line(parts[0])]
    for part in parts[1:]:
        if part.startswith("action "):
            parsed.append(parse_control_line(part.removeprefix("action ")))
            continue
        column, rest = part.split(" ", 1)
        parsed.append({"column": json.loads(column), **parse_control_line(rest)})
    return parsed


def _parse_control_with_children(line: str) -> list[dict]:
    parts = _split_pipe(line)
    parsed = [parse_control_line(parts[0])]
    for part in parts[1:]:
        if part.startswith("action "):
            parsed.append(parse_control_line(part.removeprefix("action ")))
        else:
            column, rest = part.split(" ", 1)
            parsed.append({"column": json.loads(column), **parse_control_line(rest)})
    return parsed


def test_snapshot_control_lists_and_collection_rows_round_trip() -> None:
    env = _envelope("snapshot", {
        "navigation": [{"ref": "u00:004", "role": "button", "label": 'Save "as" | again\nΕλληνικά', "selected": True}],
        "other_controls": [{"ref": "u00:005", "role": "textbox", "label": "Name", "value": "Draft"}],
        "collections": [{
            "fields": ["Name", "Status"],
            "sample_row": {"ref": "u00:006", "role": "row", "label": "Invoice", "cells": {
                "Name": {"ref": "u00:007", "role": "cell", "text": "Invoice"},
                "Status": {"ref": "u00:008", "role": "cell", "text": "Open"},
            }},
            "rows": [{"ref": "u00:009", "role": "row", "label": "Invoice", "cells": {
                "Name": {"ref": "u00:00a", "role": "cell", "text": "Invoice"},
                "Status": {"ref": "u00:00b", "role": "cell", "text": "Open"},
            }}],
        }],
    })
    out, block = compact_uia_text_blocks(env)
    assert block is not None
    assert out["data"]["navigation"] == "text_block"
    assert out["data"]["other_controls"] == "text_block"
    assert out["data"]["collections"][0]["sample_row"] == "text_block"
    assert out["data"]["collections"][0]["rows"] == "text_block"
    assert out["data"]["collections"][0]["fields"] == "text_block"
    sections = _sections(block)
    nav = parse_control_line(sections["navigation"][0])
    assert (nav["ref"], nav["role"], nav["label"], nav["selected"]) == (
        "u00:004", "button", 'Save "as" | again\nΕλληνικά', True,
    )
    other = parse_control_line(sections["other_controls"][0])
    assert (other["ref"], other["role"], other["label"], other["value"]) == (
        "u00:005", "textbox", "Name", "Draft",
    )
    assert sections["collections[0]"][0] == 'columns ["Name","Status"]'
    assert sum(line.startswith("columns ") for line in sections["collections[0]"]) == 1
    sample_row = _parse_row(sections["collections[0]"][1])
    assert sample_row[0]["sample"] is True
    row = _parse_row(sections["collections[0]"][2])
    assert [(item["ref"], item["role"], item["label"]) for item in row] == [
        ("u00:009", "row", "Invoice"), ("u00:00a", "cell", "Invoice"), ("u00:00b", "cell", "Open"),
    ]


def test_find_and_act_receipt_control_lists_use_identical_grammar() -> None:
    fixtures = [
        _envelope("find", {"matches": [{"ref": "u00:001", "role": "row", "label": "Open", "operations": ["click"],
                                          "cells": {"Name": {"ref": "u00:006", "role": "cell", "text": "Open"}}}],
                           "find": {"matches": [{"ref": "u00:002", "role": "tree", "text": "Desktop"}]}}),
        _envelope("act", {"state_changes": [{"ref": "u00:003", "role": "checkbox", "label": "Hidden", "checked": False}],
                           "post_state": {"controls": [{"ref": "u00:004", "role": "button", "label": "Save", "enabled": True}]},
                           "window_open": [{"title": "Confirm", "buttons": [{"ref": "u00:005", "role": "button", "label": "OK"}]}],
                           "windows_opened": [{"title": "Alert", "buttons": [{"ref": "u00:00c", "role": "button", "label": "Cancel"}]}]}),
    ]
    parsed = []
    for env in fixtures:
        _out, block = compact_uia_text_blocks(env)
        assert block is not None
        sections = _sections(block)
        for lines in sections.values():
            parsed.extend(item for line in lines for item in _parse_control_with_children(line))
    assert [(item["ref"], item["role"], item["label"]) for item in parsed] == [
        ("u00:001", "row", "Open"), ("u00:006", "cell", "Open"), ("u00:002", "tree", "Desktop"),
        ("u00:003", "checkbox", "Hidden"), ("u00:004", "button", "Save"),
        ("u00:005", "button", "OK"), ("u00:00c", "button", "Cancel"),
    ]
    assert parsed[3]["checked"] is False
    assert parsed[4]["enabled"] is True
    assert parse_control_line('u00:00e button "Continue Enter"') == {
        "ref": "u00:00e", "role": "button", "label": "Continue Enter",
    }


def test_act_result_line_moves_committed_fact_ahead_of_lists_without_duplication() -> None:
    env = _envelope("act", {
        "status": "completed",
        "dispatched": True,
        "committed": ['checkbox "Display playlist tree" = on (committed)'],
        "confirmed": ["state confirmed: Display playlist tree (checkbox) checked=true"],
        "state_changes": [{"ref": "u00:001", "role": "checkbox", "label": "Display playlist tree", "changes": {
            "checked": {"after": True},
        }}, {"ref": "u00:002", "role": "checkbox", "label": "Display playlist tree", "changes": {
            "checked": {"after": False},
        }}],
        "post_state": {"controls": [
            {"ref": "u00:001", "role": "checkbox", "label": "Display playlist tree", "checked": True},
            {"ref": "u00:002", "role": "checkbox", "label": "Display playlist tree", "checked": False},
        ]},
    })
    out, block = compact_uia_text_blocks(env)
    assert block is not None
    assert block.startswith('result: committed — checkbox "Display playlist tree" = on')
    assert "result" not in out["data"]
    assert "status" not in out["data"] and "dispatched" not in out["data"]
    assert "committed" not in out["data"] and "confirmed" not in out["data"]
    assert out["data"]["state_changes"] == "text_block"
    assert 'u00:002 checkbox "Display playlist tree" {"changes":{"checked":{"after":false}}}' in block
    assert 'u00:002 checkbox "Display playlist tree" {"checked":false}' in block


def test_act_result_line_distinguishes_unverified_and_not_applied() -> None:
    unverified, unverified_block = compact_uia_text_blocks(_envelope("act", {
        "action": {"op": "click", "ref": "u00:001"}, "dispatched": True,
    }))
    assert unverified_block == "result: done"
    assert "result" not in unverified["data"]
    assert "dispatched" not in unverified["data"]

    failed, failed_block = compact_uia_text_blocks(_envelope("act", {
        "status": "not_applied", "verification": 'combo readback is "Ask"',
        "readback": {"value": "Ask"},
    }))
    assert failed_block.startswith('result: not applied — "combo readback is')
    assert 'readback {"value":"Ask"}' in failed_block
    assert "verification" not in failed["data"] and "readback" not in failed["data"]


def test_act_result_lines_cover_done_readback_surface_change_and_explicit_failure_branches() -> None:
    cases = [
        ({"action": {"op": "click"}}, "result: done"),
        ({"readback": {"checked": True}}, 'result: done — readback {"checked":true}'),
        ({"windows_opened": [{"title": "Save as", "buttons": [{"label": "Save"}]}]}, 'result: done — opened "Save as"; controls listed below'),
        ({"window_open": {"title": "Alert"}}, 'result: done — opened "Alert"; snapshot it to act'),
        ({"surface_switch": {"surface": "uia-target"}}, 'result: done — opened "uia-target"; snapshot it to act'),
        ({"committed": ['checkbox "Ready" = on (committed)'], "windows_opened": [{"title": "Alert", "buttons": [{"label": "OK"}]}]}, 'result: committed — checkbox "Ready" = on; opened "Alert"; controls listed below'),
        ({"dialog_closed": {"title": "Save as", "replacement_surface": {"title": "report.ods"}}}, 'result: done — closed "Save as"; back to "report.ods"; snapshot it to act'),
        ({"verified": False}, "result: unverified"),
        ({"status": "failed", "verification": "readback did not match"}, 'result: not applied — "readback did not match"'),
        ({"file_type_mismatch": True, "file_type": "Paint project (*.paint)", "requested_extension": ".png"}, "result: not applied — file type 'Paint project (*.paint)' does not match .png"),
        ({"committed": ["old fact (committed)"], "readback": {"cell": {"ref": "A4", "content": "=SUM(A1:A3)"}}}, 'result: committed — cell A4 = "=SUM(A1:A3)"'),
        ({"confirmed": ["state confirmed: A4 (textbox) value=total"], "readback": {"cell": {"ref": "A4", "content": "=SUM(A1:A3)"}}}, 'result: observed — cell A4 = "=SUM(A1:A3)"'),
        ({"verified": True, "readback": {"cell": {"ref": "A4", "content": 2}}}, 'result: verified — cell A4 = 2'),
        ({"action": {"op": "click"}, "readback": {"selected": False},
          "confirmed": ["state confirmed: Row (option) selected=false focused"]},
         "result: observed — Row (option) selected=false focused; use select to select the row"),
        ({"action": {"op": "key", "chord": "ENTER"}, "confirmed": ["focus confirmed: Row (option) selected=false"]},
         "result: observed — focus Row (option) selected=false"),
    ]
    for data, expected in cases:
        _out, block = compact_uia_text_blocks(_envelope("act", data))
        assert block is not None
        assert block.splitlines()[0] == expected


def test_trailing_snapshot_control_lists_render_after_act_with_then_prefix():
    out, block = compact_uia_text_blocks(_envelope("act", {
        "steps": [{"op": "click", "verified": True}],
        "then": {
            "kind": "snapshot", "surface": "uia-12", "revision": 5,
            "data": {"other_controls": [{"ref": "u00:004", "role": "button", "label": "Continue"}]},
        },
    }))
    assert block is not None
    assert block.splitlines()[0] == "result: verified — click"
    assert "then.other_controls:\nu00:004 button \"Continue\"" in block
    assert out["data"]["then"]["data"]["other_controls"] == "text_block"

    find_out, find_block = compact_uia_text_blocks(_envelope("act", {
        "steps": [{"op": "click"}],
        "then": {"kind": "find", "surface": "uia-12", "revision": 5,
                 "data": {"results": [{"ref": "u00:005", "role": "textbox", "label": "Name"}]}},
    }))
    assert find_block is not None and "then.matches:\nu00:005 textbox \"Name\"" in find_block
    assert find_out["data"]["then"]["data"]["results"] == "text_block"


def test_ocr_moves_lines_and_keeps_click_at_center_not_box() -> None:
    env = _envelope("ocr", {"coordinate_frame": {"scope": "window"}, "lines": [
        {"text": 'Open "recent"\nΕλληνικά', "box": [10, 20, 30, 12], "center": [25.0, 26.0]},
    ]})
    out, block = compact_uia_text_blocks(env)
    assert out["data"]["lines"] == "text_block"
    assert block == 'lines:\n"Open \\"recent\\"\\nΕλληνικά" @25,26'
    assert "box" not in block
    # OCR center remains in the coordinate_frame units consumed by click_at.
    assert json.loads(block.splitlines()[1].rsplit(" @", 1)[0]) == 'Open "recent"\nΕλληνικά'
    assert block.endswith("@25,26")


def test_read_rows_records_stay_json_instead_of_becoming_control_lists() -> None:
    env = _envelope("read_rows", {"rows": [{"Name": "Invoice", "Status": "Open"}]})
    out, block = compact_uia_text_blocks(env)
    assert block is None
    assert out == env


def test_web_and_ax_envelopes_remain_byte_identical() -> None:
    fixture_dir = Path(__file__).parent / "fixtures" / "uia_text_blocks"
    for fixture in ("web_snapshot.json", "ax_snapshot.json"):
        raw = (fixture_dir / fixture).read_bytes().rstrip(b"\n")
        env = json.loads(raw)
        out, block = compact_uia_text_blocks(env)
        after = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()
        assert block is None
        assert after == raw


def test_multi_block_result_is_counted_and_logged_by_desktop_proxy(tmp_path) -> None:
    first = '{"surface":"uia-12","kind":"snapshot","data":{"navigation":"text_block"}}'
    second = 'navigation:\nu00:001 button "Save"'
    result = types.CallToolResult(content=[
        types.TextContent(type="text", text=first),
        types.TextContent(type="text", text=second),
    ])
    assert volume(result)["chars"] == len(first) + len(second)
    log = BenchLog(tmp_path / "server.jsonl", "task", "goal", "tiny-grounder", 10)
    proxy = DesktopProxy(child=None, log=log, forbidden=[])
    proxy.record("snapshot", {}, result, 1.0)
    log.fh.close()
    event = json.loads((tmp_path / "server.jsonl").read_text().splitlines()[0])
    assert event["chars"] == len(first) + len(second)
    assert "navigation:\nu00:001" in event["result"]


def test_fastmcp_forwards_each_text_content_block() -> None:
    serialized = json.dumps(_envelope("snapshot", {
        "navigation": [{"ref": "u00:001", "role": "button", "label": "Save"}],
    }), ensure_ascii=False, separators=(",", ":"))
    blocks = _format_tool_result(serialized)
    server = FastMCP("multi-block-test")
    server.add_tool(lambda: blocks, name="snapshot", structured_output=False)
    result = asyncio.run(server.call_tool("snapshot", {}))
    assert len(result) == 2
    assert json.loads(result[0].text)["data"]["navigation"] == "text_block"
    assert result[1].text == 'navigation:\nu00:001 button "Save"'
