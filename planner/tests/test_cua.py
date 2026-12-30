"""CUA mode: native action parsing, coordinate mapping, tiny-grounder call mapping and the session loop (synthetic)."""
from __future__ import annotations

import asyncio
import json

import pytest

from grounder_planner.client import parse_receipt
from grounder_planner.cua import dataset
from grounder_planner.cua.models import (Action, build_messages, parse, parse_on_frame, prepare_image, to_pixels,
                                         tool_calls)
from grounder_planner.cua.offline_eval import score
from grounder_planner.cua.session import CuaSession, chord, crop_box, focus_typing, pick_element, plan_action
from grounder_planner.providers.base import ProviderError, ProviderTurn, StepUsage
from grounder_planner.session import Limits, Trace

MAGE_REPLY = """<think>
The Save button is at the bottom right.
</think>

Action: Click the Save button.

<tool_call>
{"name": "computer_use", "arguments": {"action": "click", "coordinate": [999, 500]}}
</tool_call>"""

FARA_REPLY = """I need to type the city.
<tool_call>
{"name": "computer_use", "arguments": {"action": "type", "text": "Paris"}}
</tool_call>"""

SCALECUA_REPLY = """Press save.
<tool_call>
<function=computer>
<parameter=action>
key
</parameter>
<parameter=text>
ctrl+s
</parameter>
</function>
</tool_call>"""

SCALECUA_CLICK = """<tool_call>
<function=computer>
<parameter=action>
left_click
</parameter>
<parameter=coordinate>
[500, 250]
</parameter>
</function>
</tool_call>"""


def test_mage_parse_and_mapping():
    (a,) = parse("mage", MAGE_REPLY, (1000, 800))
    assert a.kind == "click"
    assert a.x == pytest.approx(999.0) and a.y == pytest.approx(500 / 999 * 799)


def test_fara_and_scalecua_formats():
    (a,) = parse("fara", FARA_REPLY, (1280, 800))
    assert a.kind == "type" and a.text == "Paris"
    (k,) = parse("scalecua", SCALECUA_REPLY, (1280, 800))
    assert k.kind == "key" and k.keys == ["ctrl", "s"]
    (c,) = parse("scalecua", SCALECUA_CLICK, (1280, 800))
    assert (c.x, c.y) == (640.0, 200.0)


def test_unparseable_and_infeasible():
    assert parse("fara", "no call here", (100, 100))[0].kind == "invalid"
    assert parse("scalecua", "[INFEASIBLE] cannot", (100, 100))[0].status == "failure"


def test_tool_calls_tolerates_missing_close_tag():
    calls = tool_calls('<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "status": "success"}}')
    assert calls[0]["arguments"]["action"] == "terminate"


def test_to_pixels_clamps():
    assert to_pixels("fara", (2000, -5), (1280, 800)) == (1280.0, 0.0)


def test_chord_maps_ctrl_to_cmd_on_mac():
    assert chord(["ctrl", "s"], "macos") == "CMD+S"
    assert chord(["ctrl", "s"], "windows") == "CTRL+S"
    assert chord(["Return"], "macos") == "ENTER"
    assert chord(["ArrowDown"], "web") == "DOWN"


def test_plan_action_desktop_and_web():
    click = Action("click", x=10.0, y=20.0)
    p = plan_action(click, "desktop", "macos", (800, 600))
    assert p.calls == [("act", {"action": {"op": "click_at", "x": 10.0, "y": 20.0}})]
    assert plan_action(click, "web", "", (800, 600)).resolve_point == (10.0, 20.0, "click")
    ref = plan_action(Action("click", ref="web-1:r2:n5"), "web", "", (800, 600))
    assert ref.calls == [("act", {"action": {"op": "click", "ref": "web-1:r2:n5"}})]
    dbl = plan_action(Action("double_click", x=1.0, y=2.0), "desktop", "windows", (800, 600))
    assert dbl.calls[0][1]["action"] == {"op": "click_at", "x": 1.0, "y": 2.0, "clicks": 2}
    assert plan_action(Action("terminate", status="success"), "web", "", (1, 1)).done == {"completed": True}
    assert plan_action(Action("terminate", text="42"), "web", "", (1, 1)).done == {"answered": "42"}
    assert "blocked" in plan_action(Action("ask", text="which one?"), "web", "", (1, 1)).done
    rc = plan_action(Action("right_click", x=125.0, y=50.0), "desktop", "macos", (1280, 800), (1.25, 1.25))
    assert rc.calls[0][1]["action"] == {"op": "click_at", "x": 100.0, "y": 40.0, "button": "right"}
    win = plan_action(Action("click", x=125.0, y=50.0), "desktop", "windows", (1280, 800), (1.25, 1.25))
    assert win.calls[0][1]["action"] == {"op": "click_at", "x": 125.0, "y": 50.0}  # uia: delivered-image pixels
    assert plan_action(Action("navigate", text="https://a.test"), "web", "", (1, 1)).calls[0][0] == "open"


def test_pick_element_smallest_box_and_crop_box():
    boxes = {"row": [0, 0, 500, 40], "button": [400, 5, 60, 30]}
    assert pick_element(420, 20, boxes) == "button"
    assert pick_element(10, 10, boxes) == "row"
    assert pick_element(900, 900, boxes) is None
    r = parse_receipt("screenshot", json.dumps({"surface": "web-1", "revision": 3, "kind": "screenshot", "data": {
        "coordinate_frame": {"capture_offset": [40.0, 100.0], "viewport": [1280, 800]},
        "image": {"size": [64, 20], "source_size": [200, 60]}}}))
    assert crop_box(r) == [40.0, 100.0, 200.0, 60.0]


def test_build_messages_shapes():
    msgs, tools = build_messages("scalecua", "Save it", ["Click at (1, 2)"], "data:image/png;base64,AA==",
                                 platform="win", elements=[{"ref": "u1", "role": "button", "label": "Save"}])
    assert tools and tools[0]["function"]["name"] == "computer"
    assert "Windows" in msgs[0]["content"]
    assert 'u1 button "Save"' in msgs[1]["content"][1]["text"]
    msgs, tools = build_messages("mage", "Save it", [], "data:image/png;base64,AA==")
    assert tools is None and "[0, 999]" in msgs[0]["content"] and "Previous actions:\nNone" in msgs[1]["content"][1]["text"]
    msgs, _ = build_messages("fara", "Save it", [], "data:image/png;base64,AA==")
    assert "1000x1000" in msgs[0]["content"] and "critical point" in msgs[0]["content"]


def test_score_click_type_key():
    item = {"gold": {"kind": "click", "box": [10, 10, 50, 20], "ref": "u7"}}
    assert score(item, [Action("click", x=30.0, y=20.0)])["correct"]
    assert not score(item, [Action("click", x=90.0, y=20.0)])["correct"]
    assert score(item, [Action("click", ref="u7")])["correct"]
    t = {"gold": {"kind": "type", "text": "Hello  World", "field_box": [0, 0, 10, 10]}}
    assert score(t, [Action("type", text="hello world")])["correct"]
    s = score(t, [Action("click", x=5.0, y=5.0), Action("type", text="x")])
    assert not s["correct"] and s["lenient"]
    k = {"gold": {"kind": "key", "chord": dataset.norm_chord("CMD+S")}}
    assert score(k, [Action("key", keys=["ctrl", "s"])])["correct"]


def test_dataset_label_matching():
    lines = [{"text": "File Edit View", "box": [0, 0, 120, 10], "words": [
        {"text": "File", "box": [0, 0, 30, 10]}, {"text": "Edit", "box": [40, 0, 30, 10]},
        {"text": "View", "box": [80, 0, 40, 10]}]},
        {"text": "Save", "box": [200, 200, 40, 12], "words": [{"text": "Save", "box": [200, 200, 40, 12]}]}]
    assert dataset.match_label("Save", lines) == [200, 200, 40, 12]
    assert dataset.match_label("Edit", lines) == [40, 0, 30, 10]
    assert dataset.match_label("Missing", lines) is None
    assert dataset.line_at(45, 5, lines, 1000)[1] == "File Edit View"  # short line: the whole line
    assert dataset.norm_chord("Command+Shift+s") == "cmd+shift+s"
    assert dataset.ref_label("u01:01m", ['{"handles": [{"ref": "u01:01m", "label": "Width"}]}']) == "Width"


# ------------------------------------------------------------------------------------------------ session


def _png(w: int, h: int) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, "PNG")
    return buf.getvalue()


def test_canvas_pad_and_stretch_map_back():
    png, mime, frame = prepare_image("mage", _png(1280, 800))
    assert mime == "image/png" and (frame.canvas_w, frame.canvas_h) == (1920, 1080)
    assert frame.sx == pytest.approx(1.35) and frame.back(1350, 540) == pytest.approx((1000.0, 400.0))
    (a,) = parse_on_frame("mage", MAGE_REPLY, frame)  # [999, 500] on the 1920x1080 canvas
    assert a.x == pytest.approx(1279.0) and a.y == pytest.approx(500 / 999 * 1079 / 1.35)
    _, _, f2 = prepare_image("scalecua", _png(1000, 500))
    assert (f2.sx, f2.sy) == (1.28, 1.44)
    (c,) = parse_on_frame("scalecua", SCALECUA_CLICK, f2)  # [500, 250] of 1000 on 1280x720
    assert (c.x, c.y) == pytest.approx((500.0, 125.0))


class FakeClient:
    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.calls: list[tuple[str, dict]] = []

    async def call(self, name: str, args: dict):
        self.calls.append((name, args))
        surface = "web-1" if self.platform == "web" else "ax-textedit"
        if name == "screenshot" and args.get("ref"):
            box = {"web-1:r1:n2": [100, 100, 80, 30], "web-1:r1:n3": [0, 0, 1280, 800]}[args["ref"]]
            data = {"coordinate_frame": {"capture_offset": box[:2]}, "image": {"source_size": box[2:]}}
            return parse_receipt(name, json.dumps({"surface": surface, "revision": 1, "kind": "screenshot",
                                                   "data": data}))
        if name == "screenshot":
            r = parse_receipt(name, json.dumps({"surface": surface, "revision": 1, "kind": "screenshot", "data": {
                "image": {"size": [640, 400], "scale": [0.5, 0.5]}}}))
            import base64

            return r.__class__(**{**r.__dict__, "images": (("image/png", base64.b64encode(_png(640, 400)).decode()),)})
        if name == "snapshot":
            return parse_receipt(name, json.dumps({"surface": surface, "revision": 1, "kind": "snapshot", "data": {
                "controls": [{"ref": "web-1:r1:n2", "role": "button", "label": "Go"},
                             {"ref": "web-1:r1:n3", "role": "main", "label": "Page"}]}}))
        return parse_receipt(name, json.dumps({"surface": surface, "revision": 2, "kind": name, "data": {}}))


class FakeProvider:
    accepts_images = True

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def complete(self, messages, tools=None):
        self.seen.append(messages)
        if not self.replies:
            raise ProviderError("no more replies")
        return ProviderTurn(content=self.replies.pop(0), usage=StepUsage(prompt_tokens=10, generated_tokens=5))


def _run(session):
    return asyncio.run(session.run())


def test_session_desktop_click_type_done(tmp_path):
    client = FakeClient("desktop")
    replies = [
        '<tool_call>{"name": "computer_use", "arguments": {"action": "click", "coordinate": [500, 500]}}</tool_call>',
        '<tool_call>{"name": "computer_use", "arguments": {"action": "type", "text": "hi"}}</tool_call>'
        '<tool_call>{"name": "computer_use", "arguments": {"action": "keypress", "keys": ["ctrl", "s"]}}</tool_call>',
        '<tool_call>{"name": "computer_use", "arguments": {"action": "terminate", "status": "success"}}</tool_call>',
    ]
    s = CuaSession(client, FakeProvider(replies), "Type hi and save", "desktop", Limits(max_turns=5),
                   Trace(tmp_path / "t.jsonl"), family="mage", desktop_os="macos")
    res = _run(s)
    assert res.outcome == "done" and res.answer == {"completed": True}
    acts = [a for n, a in client.calls if n == "act"]
    assert acts[0]["action"]["op"] == "click_at" and acts[0]["action"]["x"] == pytest.approx(500 / 999 * 1919 / 2.7 / 0.5, abs=0.4)  # image px / scale = window points
    assert acts[1]["action"] == {"op": "type", "text": "hi"}
    assert acts[2]["action"] == {"op": "key", "chord": "CMD+S"}
    assert client.calls[-1] == ("done", {"result": {"completed": True}})


def test_session_web_point_resolves_to_smallest_element(tmp_path):
    client = FakeClient("web")
    # Fara 1000-space (109, 145) on its 1440x900 canvas (640x400 x2.25) -> (69.8, 58) image px -> CSS (139.5, 116)
    replies = ['<tool_call>{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [109, 145]}}'
               '</tool_call>', '<tool_call>{"name": "computer_use", "arguments": {"action": "terminate", '
               '"answer": "done"}}</tool_call>']
    s = CuaSession(client, FakeProvider(replies), "Press Go", "web", Limits(max_turns=4), Trace(None), family="fara")
    res = _run(s)
    assert ("act", {"action": {"op": "click", "ref": "web-1:r1:n2"}}) in client.calls
    assert res.answer == {"answered": "done"}


def test_session_grounded_lists_elements_and_accepts_ref(tmp_path):
    client = FakeClient("web")
    provider = FakeProvider(['<tool_call>{"name": "computer_use", "arguments": {"action": "left_click", '
                             '"ref": "web-1:r1:n2"}}</tool_call>'])
    s = CuaSession(client, provider, "Press Go", "web", Limits(max_turns=1), Trace(None), family="fara",
                   grounded=True)
    res = _run(s)
    assert 'web-1:r1:n2 button "Go"' in provider.seen[0][1]["content"][1]["text"]
    assert ("act", {"action": {"op": "click", "ref": "web-1:r1:n2"}}) in client.calls
    assert res.outcome == "turn_cap"


def test_session_invalid_reply_is_noted(tmp_path):
    provider = FakeProvider(["I am not sure.", '<tool_call>{"name": "computer_use", "arguments": '
                                               '{"action": "terminate", "status": "failure"}}</tool_call>'])
    s = CuaSession(FakeClient("desktop"), provider, "x", "desktop", Limits(max_turns=3), Trace(None), family="mage")
    res = _run(s)
    assert res.invalid_calls == 1 and "blocked" in res.answer
    assert "no valid tool call" in provider.seen[1][1]["content"][1]["text"]


def test_provider_rejects_remote_endpoint():
    from grounder_planner.providers.openai_vlm import OpenAIVlmProvider

    with pytest.raises(ProviderError):
        OpenAIVlmProvider("https://api.example.com")


def test_focus_typing_clicks_named_point_but_not_origin():
    out = focus_typing([Action("type", x=120.0, y=40.0, text="hi"), Action("type", x=0.0, y=0.0, text="yo")])
    assert [a.kind for a in out] == ["click", "type", "type"] and (out[0].x, out[0].y) == (120.0, 40.0)


def test_session_desktop_one_point_per_screenshot(tmp_path):
    # click_at is one-shot per screenshot: a second point in the same reply waits for the next screenshot
    client = FakeClient("desktop")
    two = ('<tool_call>{"name": "computer_use", "arguments": {"action": "click", "coordinate": [100, 100]}}</tool_call>'
           '<tool_call>{"name": "computer_use", "arguments": {"action": "type", "text": "a"}}</tool_call>'
           '<tool_call>{"name": "computer_use", "arguments": {"action": "click", "coordinate": [900, 900]}}</tool_call>')
    done = '<tool_call>{"name": "computer_use", "arguments": {"action": "terminate", "status": "success"}}</tool_call>'
    s = CuaSession(client, FakeProvider([two, done]), "g", "desktop", Limits(max_turns=5), Trace(tmp_path / "t.jsonl"),
                   family="mage", desktop_os="windows")
    assert _run(s).outcome == "done"
    ops = [a["action"]["op"] for n, a in client.calls if n == "act"]
    assert ops == ["click_at", "type"]
    assert [n for n, _ in client.calls].count("screenshot") == 2


def test_canvas_override_keeps_fit_mode_and_maps_back():
    from grounder_planner.cua.models import parse_canvas

    assert parse_canvas("1024x640") == (1024, 640) and parse_canvas("") is None and parse_canvas("big") is None
    _, _, f = prepare_image("fara", _png(1280, 800), (1024, 640))
    assert (f.canvas_w, f.canvas_h) == (1024, 640) and f.sx == pytest.approx(0.8)
    assert f.back(512, 320) == pytest.approx((640.0, 400.0))


def test_mlx_server_prefix_helpers():
    from grounder_planner.cua.mlx_server import common_prefix, first_media

    assert common_prefix([1, 2, 3, 4], [1, 2, 9]) == 2 and common_prefix([], [1]) == 0
    assert first_media([5, 6, 99, 99, 7], {99}) == 2 and first_media([1, 2], {99}) == -1


def test_provider_sends_think_budget():
    import httpx

    from grounder_planner.providers.openai_vlm import OpenAIVlmProvider

    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})

    p = OpenAIVlmProvider("http://127.0.0.1:8095", think_budget=64)
    p.client = httpx.Client(transport=httpx.MockTransport(handler))
    assert p.complete([{"role": "user", "content": "hi"}]).content == "ok"
    assert seen["think_budget"] == 64
    seen.clear()
    p.think_budget = None
    p.complete([{"role": "user", "content": "hi"}])
    assert "think_budget" not in seen
