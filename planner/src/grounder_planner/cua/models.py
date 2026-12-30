"""Native prompt and action formats of the computer-use models, and a parser into one action type.

Each family is reproduced from its own harness:

- ``mage``: microsoft/Mage-VL-Cowork, ``MAGEGUIAgent`` (osworld_eval/mm_agents/mage_gui_agent.py on the model repo,
  Apache-2.0). The GUI-only prompt, not the hybrid one: the product never hands a model a shell. JSON tool calls,
  coordinates in [0, 999].
- ``fara``: microsoft/Fara1.5-4B/9B, ``Fara15Agent`` (github.com/microsoft/fara, MIT). Identity + critical points +
  the ``computer_use`` browser tool in the system prompt, JSON tool calls, coordinates on a 1000x1000 display.
- ``scalecua``: extreme1228/ScaleCUA-qwen3.5-osworld, ``ScaleCUAOSWorldAgent`` (github.com/THUDM/SCALE-CUA,
  osworld_eval, Apache-2.0). Anthropic-style ``computer`` tool passed as chat-template tools (Qwen3.5 XML calls),
  coordinates relative on 1000x1000.
- ``holo``: Hcompany/Holo4-35B-A3B. Uses the same Qwen-template ``computer`` tool as scalecua (the model card gives no
  fixed action schema of its own).

Grounded mode adds tiny-grounder's element list (ref, role, label) to the user turn and lets the model put a
``"ref"`` in its call instead of a coordinate. The models were not trained on that, so it is an add-on, not native.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from typing import Any

FAMILIES = ("mage", "fara", "scalecua", "holo")


@dataclass
class Action:
    """One parsed model action. Coordinates are pixels of the image the model was shown."""

    kind: str  # click | double_click | right_click | triple_click | move | drag | type | key | scroll | wait |
    # navigate | back | search | ask | terminate | screenshot | invalid
    x: float | None = None
    y: float | None = None
    x2: float | None = None
    y2: float | None = None
    text: str | None = None
    keys: list[str] = field(default_factory=list)
    ref: str | None = None
    scroll_dy: float | None = None
    status: str | None = None
    raw: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], {}) and k != "raw"}


# ------------------------------------------------------------------------------------------------ input frame

# Each harness shows its model one screen size, and the coordinate head is tied to it (measured: Mage-VL-Cowork
# misses by 100-215 px on a 1280x800 image and by 11-51 px on the same image padded to 1920x1080).
# pad: scale to fit, keep the aspect ratio, pad right/bottom; stretch: resize to exactly that size.
CANVAS = {
    "mage": (1920, 1080, "pad"),  # MAGEHybridAgent: 1920x1080 OSWorld desktop
    "fara": (1440, 900, "pad"),  # Fara15AgentConfig: 1440x900 browser viewport
    "scalecua": (1280, 720, "stretch"),  # ScaleCUAOSWorldAgent: resize_image(screenshot, 1280, 720)
    "holo": (1280, 720, "stretch"),
}


@dataclass(frozen=True)
class Frame:
    """How the delivered screenshot was placed on the model's canvas, to map model pixels back."""

    width: int  # delivered image
    height: int
    canvas_w: int
    canvas_h: int
    sx: float
    sy: float

    def back(self, x: float, y: float) -> tuple[float, float]:
        return (max(0.0, min(self.width - 1.0, x / self.sx)), max(0.0, min(self.height - 1.0, y / self.sy)))


def parse_canvas(spec: str) -> tuple[int, int] | None:
    """"1024x640" -> (1024, 640); "" -> None (the family's own canvas)."""
    m = re.fullmatch(r"\s*(\d{2,5})\s*[xX×]\s*(\d{2,5})\s*", spec or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def prepare_image(family: str, data: bytes, canvas: tuple[int, int] | None = None) -> tuple[bytes, str, Frame]:
    """The screenshot as the family's harness would show it: (PNG bytes, mime, frame). Needs Pillow (extra cua).

    `canvas` overrides the size (same fit mode), e.g. a smaller frame with the harness's aspect ratio for speed."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        im = im.convert("RGB")
        w, h = im.size
        cw, ch, mode = CANVAS.get(family, (w, h, "stretch"))
        if canvas:
            cw, ch = canvas
        if mode == "stretch":
            out, sx, sy = im.resize((cw, ch), Image.BICUBIC), cw / w, ch / h
        else:
            s = min(cw / w, ch / h)
            nw, nh = max(1, round(w * s)), max(1, round(h * s))
            out = Image.new("RGB", (cw, ch), (0, 0, 0))
            out.paste(im.resize((nw, nh), Image.BICUBIC), (0, 0))
            sx, sy = nw / w, nh / h
        buf = io.BytesIO()
        out.save(buf, "PNG")
    return buf.getvalue(), "image/png", Frame(w, h, cw, ch, sx, sy)


def parse_on_frame(family: str, text: str, frame: Frame) -> list["Action"]:
    """parse() on the canvas, with every coordinate mapped back to delivered-image pixels."""
    actions = parse(family, text, (frame.canvas_w, frame.canvas_h))
    for a in actions:
        if a.x is not None and a.y is not None:
            a.x, a.y = frame.back(a.x, a.y)
        if a.x2 is not None and a.y2 is not None:
            a.x2, a.y2 = frame.back(a.x2, a.y2)
        if a.scroll_dy is not None:
            a.scroll_dy = a.scroll_dy / frame.sy
    return actions


# ------------------------------------------------------------------------------------------------ prompts


def _mage_prompt() -> str:
    return resources.files("grounder_planner.cua").joinpath("prompts/mage_gui.txt").read_text()


FARA_IDENTITY = (
    "You are Fara, a computer use agent (CUA) specialized for web browsers. You are developed by Microsoft AI "
    "Frontiers. You assist users with completing and automating tasks that require the use of a web browser.\n\n"
    "The model was trained in the timeframe of January - April 2026. You can effectively perform tasks even beyond "
    "this range by accessing the web browser and using the latest information on the live web. But your knowledge "
    "cutoff is limited to early 2026, so you may not be aware of events or developments that occurred after that "
    "time, without explicitly browsing and searching for latest information on the web.\n\n"
    "This edition of the model was trained using SFT on top of Qwen3.5-9B, using a synthetic data mixture generated "
    "and developed by Microsoft AI Frontiers."
)

FARA_CRITICAL_POINTS = (
    "A critical point is a situation where we must pause and request information or confirmation from the user "
    "before proceeding. There are three types:\n\n"
    "Case 1: Missing User Information — The task requires personal information that the user has not provided (e.g., "
    "email, phone number, address, payment details). Never fabricate or assume personal information. Fill in only "
    "what the user has explicitly provided, then pause and ask for any missing required fields. (e.g., form requires "
    "phone number but user only gave name and email -> fill name and email, then ask for phone number.) If the user "
    "has provided all required information, proceed without stopping.\n\n"
    "Case 2: Underspecified Task — The task description is ambiguous or missing details needed to make a decision at "
    "the current step. Pause and ask for clarification. (e.g., user asks to book a flight but doesn't specify "
    "destination -> ask for destination.) If the user's instructions contain all information needed for the current "
    "decision, proceed without stopping.\n\n"
    "Case 3: Irreversible Action — We are about to perform an action that cannot be undone (e.g., submitting a form, "
    "completing a purchase, sending a message, deleting data). If the user explicitly authorized the action (e.g., "
    "\"submit the form\", \"complete the purchase\", \"you have my permission to submit\") -> proceed without "
    "stopping. If the user did NOT explicitly authorize the action -> stop and ask for confirmation. (e.g., \"fill "
    "out a form\" with no mention of submitting -> fill the form, then ask before submitting; \"fill out and submit "
    "a form\" -> fill and submit without stopping.)\n\n"
    "Only stop at a critical point if (1) required information is missing, (2) the task is ambiguous, OR (3) an "
    "irreversible action lacks explicit user authorization. If the user has provided all necessary information AND "
    "explicitly authorized the action, proceed without interruption."
)

FARA_ACTIONS = [
    "key", "type", "mouse_move", "left_click", "left_click_drag", "right_click", "double_click", "triple_click",
    "scroll", "hscroll", "visit_url", "history_back", "web_search", "read_page_answer_question",
    "pause_and_memorize_fact", "ask_user_question", "wait", "terminate",
]

FARA_ACTION_DOC = """The action to perform. The available actions are:
* `key`: Performs key down presses on the arguments passed in order, then performs key releases in reverse order. Includes "Enter", "Alt", "Shift", "Tab", "Control", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Shift", etc.
* `type`: Type a string of text on the keyboard.
* `mouse_move`: Move the cursor to a specified (x, y) pixel coordinate on the screen.
* `left_click`: Click the left mouse button.
* `double_click`: Double-click the left mouse button.
* `right_click`: Click the right mouse button.
* `triple_click`: Triple-click the left mouse button (e.g. to select a line of text).
* `left_click_drag`: Click and drag the cursor to a specified (x, y) pixel coordinate on the screen.
* `scroll`: Performs a scroll of the mouse scroll wheel.
* `hscroll`: Performs a horizontal scroll (mapped to regular scroll).
* `visit_url`: Visit a specified URL.
* `history_back`: Go back to the previous page in the browser history.
* `web_search`: Perform a web search with a specified query.
* `read_page_answer_question`: Read the current page content and answer a question about it.
* `pause_and_memorize_fact`: Pause and memorize a fact for future reference.
* `ask_user_question`: Ask the user a clarifying question and wait for a response.
* `wait`: Wait specified seconds for the change to happen.
* `terminate`: Terminate the current task and provide the final answer."""


def _fara_tool(display: int = 1000) -> dict:
    desc = (
        "Use a mouse and keyboard to interact with a computer, and take screenshots.\n"
        "* This is an interface to a desktop GUI. You do not have access to a terminal or applications menu. You must "
        "click on desktop icons to start applications.\n"
        "* Some applications may take time to start or process actions, so you may need to wait and take successive "
        "screenshots to see the results of your actions. E.g. if you click on Firefox and a window doesn't open, try "
        "wait and taking another screenshot.\n"
        f"* The screen's resolution is {display}x{display}.\n"
        "* Whenever you intend to move the cursor to click on an element like an icon, you should consult a "
        "screenshot to determine the coordinates of the element before moving the cursor.\n"
        "* If you tried clicking on a program or link but it failed to load, even after waiting, try adjusting your "
        "cursor position so that the tip of the cursor visually falls on the element that you want to click.\n"
        "* Make sure to click any buttons, links, icons, etc with the cursor tip in the center of the element. Don't "
        "click boxes on their edges."
    )
    req = "Required by `action=left_click`, `action=double_click`, `action=right_click`, `action=triple_click`, " \
          "`action=left_click_drag`, and `action=mouse_move`."
    params = {
        "properties": {
            "action": {"description": FARA_ACTION_DOC, "enum": FARA_ACTIONS, "type": "string"},
            "keys": {"description": "Required only by `action=key`.", "type": "array"},
            "text": {"description": "Required only by `action=type`.", "type": "string"},
            "coordinate": {"description": "(x, y): The x (pixels from the left edge) and y (pixels from the top edge) "
                                          "coordinates to move the mouse to. " + req, "type": "array"},
            "pixels": {"description": "The amount of scrolling to perform. Positive values scroll up, negative values "
                                      "scroll down. Required only by `action=scroll` and `action=hscroll`.",
                       "type": "number"},
            "url": {"description": "The URL to visit. Required only by `action=visit_url`.", "type": "string"},
            "query": {"description": "The query to search for. Required only by `action=web_search`.",
                      "type": "string"},
            "fact": {"description": "The fact to remember for the future. Required only by "
                                    "`action=pause_and_memorize_fact`.", "type": "string"},
            "question": {"description": "The question to ask. Required by `action=read_page_answer_question` and "
                                        "`action=ask_user_question`.", "type": "string"},
            "time": {"description": "The seconds to wait. Required only by `action=wait`.", "type": "number"},
            "answer": {"description": "The final answer for the task. Required only by `action=terminate`.",
                       "type": "string"},
        },
        "required": ["action"],
        "type": "object",
    }
    return {"type": "function", "function": {"name": "computer_use", "description": desc, "parameters": params}}


def fara_system_prompt() -> str:
    tool = json.dumps(_fara_tool(), ensure_ascii=False)
    return (FARA_IDENTITY + "\n\n" + FARA_CRITICAL_POINTS + "\n\n"
            "You are provided with function signatures within <tools></tools> XML tags:\n<tools>\n" + tool +
            "\n</tools>\n\nFor each function call, return a json object with function name and arguments within "
            "<tool_call></tool_call> XML tags:\n<tool_call>\n"
            '{"name": <function-name>, "arguments": <args-json-object>}\n</tool_call>')


SCALECUA_ACTION_DOC = (
    "The action to perform. The available actions are:\n* `key`: Press a key or key-combination on the keyboard.\n"
    "  - This supports xdotool's `key` syntax.\n  - Examples: \"a\", \"Return\", \"alt+Tab\", \"ctrl+s\", \"Up\", "
    "\"KP_0\" (for the numpad 0 key).\n* `hold_key`: Hold down a key or multiple keys for a specified duration (in "
    "seconds). Supports the same syntax as `key`.\n* `type`: Type a string of text on the keyboard.\n"
    "* `cursor_position`: Get the current (x, y) pixel coordinate of the cursor on the screen.\n* `mouse_move`: Move "
    "the cursor to a specified (x, y) pixel coordinate on the screen.\n* `left_mouse_down`: Press the left mouse "
    "button.\n* `left_mouse_up`: Release the left mouse button.\n* `left_click`: Click the left mouse button at the "
    "specified (x, y) pixel coordinate on the screen. You can also include a key combination to hold down while "
    "clicking using the `text` parameter.\n* `left_click_drag`: Click and drag the cursor from `start_coordinate` to a "
    "specified (x, y) pixel coordinate on the screen.\n* `right_click`: Click the right mouse button at the specified "
    "(x, y) pixel coordinate on the screen.\n* `middle_click`: Click the middle mouse button at the specified (x, y) "
    "pixel coordinate on the screen.\n* `double_click`: Double-click the left mouse button at the specified (x, y) "
    "pixel coordinate on the screen.\n* `triple_click`: Triple-click the left mouse button at the specified (x, y) "
    "pixel coordinate on the screen.\n* `scroll`: Scroll the screen in a specified direction by a specified amount of "
    "clicks of the scroll wheel, at the specified (x, y) pixel coordinate. DO NOT use PageUp/PageDown to scroll.\n"
    "* `wait`: Wait for a specified duration (in seconds).\n* `screenshot`: Take a screenshot of the screen."
)


def scalecua_tools() -> list[dict]:
    desc = (
        "Use a mouse and keyboard to interact with a computer, and take screenshots.\n"
        "* This is an interface to a desktop GUI. You do not have direct access to a terminal (you may have access to "
        "a terminal application) or applications menu. You must click on desktop icons to start applications.\n"
        "* Some applications may take time to start or process actions, so you may need to wait to see the results of "
        "your actions. E.g. if you click on Firefox and a window doesn't open, try waiting before taking another "
        "screenshot.\n* The screen's resolution is 1000x1000.\n"
        "* You should ONLY call mouse_move if you intend to hover over an element without clicking. Otherwise, use the "
        "click or drag functions directly.\n"
        "* Whenever you intend to click on an element like an icon, you should consult a screenshot to determine the "
        "coordinates of the element before moving the cursor.\n"
        "* If you tried clicking on a program or link but it failed to load, even after waiting, try adjusting your "
        "click location so that the tip of the cursor visually falls on the element that you want to click.\n"
        "* Make sure to click any buttons, links, icons, etc with the cursor tip in the center of the element. Don't "
        "click boxes on their edges unless asked."
    )
    xy = "(x, y): The x (pixels from the left edge) and y (pixels from the top edge) coordinates"
    return [{"type": "function", "function": {"name": "computer", "description": desc, "parameters": {
        "type": "object",
        "properties": {
            "action": {"description": SCALECUA_ACTION_DOC, "type": "string", "enum": [
                "key", "hold_key", "type", "cursor_position", "mouse_move", "left_mouse_down", "left_mouse_up",
                "left_click", "left_click_drag", "right_click", "middle_click", "double_click", "triple_click",
                "scroll", "wait", "screenshot"]},
            "coordinate": {"description": xy + " to move the mouse to. Required only by `action=mouse_move` and "
                                               "`action=left_click_drag`.", "type": "array",
                           "items": {"type": "integer"}},
            "duration": {"description": "The duration to hold the key down for. Required only by `action=hold_key` "
                                        "and `action=wait`.", "type": "integer"},
            "scroll_amount": {"description": "The number of 'clicks' to scroll. Required only by `action=scroll`.",
                              "type": "integer"},
            "scroll_direction": {"description": "The direction to scroll the screen. Required only by "
                                                "`action=scroll`.", "enum": ["up", "down", "left", "right"],
                                 "type": "string"},
            "start_coordinate": {"description": xy + " to start the drag from. Required only by "
                                                     "`action=left_click_drag`.", "type": "array",
                                 "items": {"type": "integer"}},
            "text": {"description": "Required only by `action=type`, `action=key`, and `action=hold_key`. Can also be "
                                    "used by click or scroll actions to hold down keys while clicking or scrolling.",
                     "type": "string"},
        },
        "required": ["action"]}}}]


def scalecua_system_prompt(platform: str) -> str:
    os_name = {"mac": "macOS", "win": "Windows"}.get(platform, "desktop")
    today = date.today().strftime("%A, %B %d, %Y")
    # The released prompt describes the OSWorld Ubuntu VM (bash, sudo password). The product has no shell, so only the
    # GUI lines are kept, with the OS name of the machine the model really sees.
    return (
        "<SYSTEM_CAPABILITY>\n"
        f"* You are utilising a {os_name} computer.\n"
        "* When viewing a page it can be helpful to zoom out so that you can see everything on the page.  Either that, "
        "or make sure you scroll down to see everything before deciding something isn't available.\n"
        "* When using your computer function calls, they take a while to run and send back to you.  Where "
        "possible/feasible, try to chain multiple of these calls all into one function calls request.\n"
        "* TASK FEASIBILITY: You can declare a task infeasible at any point during execution. If you determine that a "
        "task cannot be completed, you MUST output exactly \"[INFEASIBLE]\" (including the square brackets) anywhere in "
        "your response.\n"
        f"* The current date is {today}.\n"
        "</SYSTEM_CAPABILITY>"
    )


def _elements_text(elements: list[dict]) -> str:
    rows = [f'{e["ref"]} {e.get("role", "")} "{e["label"]}"' for e in elements]
    return ("\n\nInteractive elements on screen (ref role \"label\"):\n" + "\n".join(rows) +
            "\nTo act on one of these elements you may give its ref in the call as \"ref\" instead of a coordinate.")


def build_messages(family: str, goal: str, history: list[str], image_url: str, *, platform: str = "mac",
                   elements: list[dict] | None = None) -> tuple[list[dict], list[dict] | None]:
    """Messages (OpenAI chat shape, image as an image_url part) and chat-template tools for one decision.

    `history` is the folded list of earlier actions (each family folds history this way past its window)."""
    grounded = _elements_text(elements) if elements else ""
    image = {"type": "image_url", "image_url": {"url": image_url}}
    if family == "mage":
        prev = "\n".join(f"Step {i + 1}: {h}" for i, h in enumerate(history)) or "None"
        text = ("\nPlease generate the next move according to the UI screenshot, instruction and previous actions.\n\n"
                f"Instruction: {goal}\n\nPrevious actions:\n{prev}") + grounded
        return [{"role": "system", "content": _mage_prompt()},
                {"role": "user", "content": [image, {"type": "text", "text": text}]}], None
    if family == "fara":
        text = goal
        if history:
            text += "\n\nActions taken so far:\n" + "\n".join(f"{i + 1}. {h}" for i, h in enumerate(history))
        text += grounded
        return [{"role": "system", "content": fara_system_prompt()},
                {"role": "user", "content": [image, {"type": "text", "text": text}]}], None
    if family in ("scalecua", "holo"):
        text = goal
        if history:
            text += "\n\nActions taken so far:\n" + "\n".join(f"{i + 1}. {h}" for i, h in enumerate(history))
        text += grounded
        return [{"role": "system", "content": scalecua_system_prompt(platform)},
                {"role": "user", "content": [image, {"type": "text", "text": text}]}], scalecua_tools()
    raise ValueError(f"unknown CUA family {family!r}")


# ------------------------------------------------------------------------------------------------ parsing

_TOOL_CALL = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.S)
_FUNC = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|$)", re.S)
_PARAM = re.compile(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", re.S)


def _loads(text: str) -> Any:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    return None


def tool_calls(text: str) -> list[dict]:
    """Every {"name", "arguments"} in a reply: JSON calls (Mage, Fara) or Qwen3.5 XML calls (ScaleCUA, Holo)."""
    out: list[dict] = []
    for block in _TOOL_CALL.findall(text):
        fm = _FUNC.search(block)
        if fm:
            args: dict[str, Any] = {}
            for k, v in _PARAM.findall(fm.group(2)):
                parsed = _loads(v) if v[:1] in "[{\"" or re.fullmatch(r"-?\d+(\.\d+)?", v) else None
                args[k] = parsed if parsed is not None else v
            out.append({"name": fm.group(1), "arguments": args})
            continue
        obj = _loads(block)
        if isinstance(obj, dict) and "name" in obj:
            args = obj.get("arguments") or {}
            if isinstance(args, str):
                args = _loads(args) or {}
            out.append({"name": obj["name"], "arguments": args})
    return out


def _xy(value: Any) -> tuple[float, float] | None:
    if isinstance(value, str):
        nums = re.findall(r"-?\d+(?:\.\d+)?", value)
        value = [float(n) for n in nums[:2]] if len(nums) >= 2 else None
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return float(value[0]), float(value[1])
        except (TypeError, ValueError):
            return None
    return None


def scale_of(family: str) -> float:
    """The model's coordinate space: Mage [0, 999]; Fara, ScaleCUA, Holo a 1000x1000 display."""
    return 999.0 if family == "mage" else 1000.0


def to_pixels(family: str, xy: tuple[float, float], size: tuple[int, int]) -> tuple[float, float]:
    w, h = size
    s = scale_of(family)
    x = max(0.0, min(s, xy[0]))
    y = max(0.0, min(s, xy[1]))
    if family == "mage":  # MAGEGUIAgent._norm_to_px
        return x / 999.0 * (w - 1), y / 999.0 * (h - 1)
    return x * w / 1000.0, y * h / 1000.0


def _keys(args: dict) -> list[str]:
    keys = args.get("keys")
    if isinstance(keys, str):
        keys = re.split(r"[+\s]+", keys)
    if not keys and isinstance(args.get("text"), str):
        keys = re.split(r"\+", args["text"])
    return [str(k) for k in keys or [] if str(k).strip()]


def parse(family: str, text: str, size: tuple[int, int]) -> list[Action]:
    """The actions in one model reply, coordinates mapped to image pixels."""
    calls = tool_calls(text)
    if not calls:
        if "[INFEASIBLE]" in text:
            return [Action("terminate", status="failure", text="infeasible")]
        return [Action("invalid", text=text[-300:])]
    out = []
    for call in calls:
        args = call["arguments"] if isinstance(call["arguments"], dict) else {}
        act = str(args.get("action", "")).lower()
        ref = args.get("ref") if isinstance(args.get("ref"), str) else None
        xy = _xy(args.get("coordinate"))
        px = to_pixels(family, xy, size) if xy else (None, None)
        kind = {"click": "click", "left_click": "click", "double_click": "double_click", "right_click": "right_click",
                "triple_click": "triple_click", "middle_click": "click", "move": "move", "mouse_move": "move",
                "type": "type", "key": "key", "keypress": "key", "hold_key": "key", "scroll": "scroll",
                "hscroll": "scroll", "wait": "wait", "terminate": "terminate", "visit_url": "navigate",
                "history_back": "back", "web_search": "search", "ask_user_question": "ask",
                "screenshot": "screenshot", "drag": "drag", "left_click_drag": "drag",
                "read_page_answer_question": "screenshot", "pause_and_memorize_fact": "wait"}.get(act)
        if kind is None:
            out.append(Action("invalid", raw=call))
            continue
        if act == "click" and args.get("button") == "right":
            kind = "right_click"
        a = Action(kind, x=px[0], y=px[1], ref=ref, raw=call)
        if kind == "type":
            a.text = str(args.get("text", ""))
        elif kind == "key":
            a.keys = _keys(args)
        elif kind == "drag":
            start = _xy(args.get("start") or args.get("start_coordinate"))
            end = _xy(args.get("end")) or xy
            if start:
                a.x, a.y = to_pixels(family, start, size)
            if end:
                a.x2, a.y2 = to_pixels(family, end, size)
        elif kind == "scroll":
            if "scroll_y" in args:
                a.scroll_dy = float(args.get("scroll_y") or 0) / 999.0 * size[1]
            elif "pixels" in args:
                a.scroll_dy = float(args.get("pixels") or 0) / 1000.0 * size[1]
            else:
                amount = float(args.get("scroll_amount") or 3)
                a.scroll_dy = amount * 100.0 * (1 if args.get("scroll_direction") == "up" else -1)
        elif kind == "terminate":
            a.status = str(args.get("status") or "success")
            a.text = str(args.get("answer") or args.get("msg_to_user") or "") or None
        elif kind == "navigate":
            a.text = str(args.get("url", ""))
        elif kind in ("search", "ask"):
            a.text = str(args.get("query") or args.get("question") or "")
        out.append(a)
    return out
