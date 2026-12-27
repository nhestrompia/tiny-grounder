from grounder_planner.history import STUB_MARK, stub, window_messages


def _msgs(n):
    out = [{"role": "system", "content": "sys"}, {"role": "user", "content": "goal"}]
    for i in range(n):
        out.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function",
                                                                        "function": {"name": "snapshot", "arguments": "{}"}}]})
        out.append({"role": "tool", "tool_call_id": f"c{i}", "name": "snapshot", "content": f"receipt {i} " + "x" * 300})
    return out


def test_window_keeps_last_receipts_and_stubs_older():
    msgs = _msgs(5)
    w = window_messages(msgs, 3, 120)
    tools = [m["content"] for m in w if m["role"] == "tool"]
    assert [t.endswith(STUB_MARK) for t in tools] == [True, True, False, False, False]
    assert tools[0].startswith("receipt 0 ") and len(tools[0]) == 120 + len(STUB_MARK)
    assert w[:2] == msgs[:2] and [m for m in w if m["role"] == "assistant"] == [m for m in msgs if m["role"] == "assistant"]
    assert msgs[3]["content"].startswith("receipt 0 ") and not msgs[3]["content"].endswith(STUB_MARK)  # input untouched


def test_window_off_or_short_history_unchanged():
    msgs = _msgs(2)
    assert window_messages(msgs, 0) == msgs and window_messages(msgs, 3) == msgs
    assert stub("a  b\n c", 120) == "a b c"
