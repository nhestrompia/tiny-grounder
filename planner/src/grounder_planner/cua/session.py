"""CUA mode (``planner.mode = "cua"``): a computer-use VLM drives tiny-grounder from screenshots.

Each turn: tiny-grounder ``screenshot`` -> the model's own prompt (models.build_messages) -> its native action ->
tiny-grounder calls:

- pixel click on the desktop -> ``act {"op": "click_at", "x", "y"}`` (tiny-grounder takes delivered-image pixels);
- pixel click on the web -> the smallest listed element whose box holds the point (boxes from tiny-grounder's own
  ``screenshot(ref=...)`` crop frames, cached per page revision) -> ``act {"op": "click", "ref"}``;
- a ref (grounded mode) -> ``act {"op": "click", "ref"}`` on either platform;
- typing -> ``act {"op": "type", "text"}`` (ref-less: types into the focused control);
- keys -> ``act {"op": "key", "chord"}``, CTRL mapped to CMD on macOS (the models were trained on Linux/Windows);
- scroll -> ``act {"op": "scroll", "direction", "pages"}``; web navigate/back -> ``open`` / ``act back``;
- terminate -> ``done`` (completed, answered when it carries text, blocked on failure); ask -> ``done blocked``.

History is folded to one line per earlier action (Mage's folding past its window; Fara and ScaleCUA keep several
screenshots, here they get the latest one plus the folded lines). tiny-grounder itself is unchanged.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from ..client import GrounderError, Receipt
from ..providers.base import ProviderError
from ..session import Limits, SessionResult, Trace
from .models import Action, build_messages, parse_canvas, parse_on_frame, prepare_image

MAC_KEYS = {"ctrl": "CMD", "control": "CMD", "cmd": "CMD", "command": "CMD", "super": "CMD", "meta": "CMD",
            "win": "CMD"}
WIN_KEYS = {"ctrl": "CTRL", "control": "CTRL", "cmd": "CTRL", "command": "CTRL", "super": "WIN", "meta": "WIN",
            "win": "WIN"}
NAMED = {"alt": "ALT", "option": "ALT", "shift": "SHIFT", "enter": "ENTER", "return": "ENTER", "kp_enter": "ENTER",
         "esc": "ESCAPE", "escape": "ESCAPE", "tab": "TAB", "space": "SPACE", " ": "SPACE", "backspace": "BACKSPACE",
         "delete": "DELETE", "del": "DELETE", "home": "HOME", "end": "END", "pageup": "PAGEUP", "page_up": "PAGEUP",
         "prior": "PAGEUP", "pagedown": "PAGEDOWN", "page_down": "PAGEDOWN", "next": "PAGEDOWN", "up": "UP",
         "down": "DOWN", "left": "LEFT", "right": "RIGHT", "arrowup": "UP", "arrowdown": "DOWN",
         "arrowleft": "LEFT", "arrowright": "RIGHT", "insert": "INSERT"}


def chord(keys: list[str], desktop_os: str) -> str:
    """tiny-grounder chord for a model key list: ["ctrl", "s"] -> CMD+S on macOS, CTRL+S elsewhere."""
    table = MAC_KEYS if desktop_os == "macos" else WIN_KEYS
    parts: list[str] = []
    for key in keys:
        for k in re.split(r"\+", str(key)) if len(str(key)) > 1 else [str(key)]:
            low = k.strip().lower()
            if not low and k != " ":
                continue
            name = table.get(low) or NAMED.get(low if low else " ") or (low.upper() if re.fullmatch(r"f\d{1,2}", low)
                                                                         else k.strip().upper())
            parts.append(name)
    return "+".join(parts)


@dataclass
class Plan:
    """What to send for one model action: tiny-grounder calls, a point to resolve on the web, or the end."""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    resolve_point: tuple[float, float, str] | None = None  # (x, y, op) on a web page: find the element first
    done: dict[str, Any] | None = None
    unsupported: str = ""


COORDINATE_OPS = ("click", "double_click", "triple_click", "right_click", "drag")


def plan_action(a: Action, platform: str, desktop_os: str, image_size: tuple[int, int],
                image_scale: tuple[float, float] = (1.0, 1.0)) -> Plan:
    """tiny-grounder calls for one model action. Desktop points are image pixels of the screenshot: Windows
    click_at takes those, macOS takes window points (image pixels / image.scale)."""
    sx, sy = (image_scale if desktop_os == "macos" else (1.0, 1.0))
    sx, sy = (sx or 1.0), (sy or 1.0)
    if a.ref and a.kind in ("click", "double_click", "triple_click", "right_click"):
        op = "context_menu" if a.kind == "right_click" and platform == "desktop" else "click"
        return Plan(calls=[("act", {"action": {"op": op, "ref": a.ref}})])
    if a.kind in ("click", "double_click", "triple_click", "right_click"):
        if a.x is None or a.y is None:
            return Plan(unsupported=f"{a.kind} without a coordinate")
        if platform == "web":
            return Plan(resolve_point=(a.x, a.y, a.kind))
        step: dict[str, Any] = {"op": "click_at", "x": round(a.x / sx, 1), "y": round(a.y / sy, 1)}
        n = {"click": 1, "double_click": 2, "triple_click": 3, "right_click": 1}[a.kind]
        if n > 1:
            step["clicks"] = n
        if a.kind == "right_click":
            step["button"] = "right"
        return Plan(calls=[("act", {"action": step})])
    if a.kind == "type":
        step: dict[str, Any] = {"op": "type", "text": a.text or ""}
        if a.ref:
            step["ref"] = a.ref
        return Plan(calls=[("act", {"action": step})])
    if a.kind == "key":
        c = chord(a.keys, desktop_os if platform == "desktop" else "web")
        return Plan(calls=[("act", {"action": {"op": "key", "chord": c}})]) if c else Plan(unsupported="empty key")
    if a.kind == "scroll":
        dy = a.scroll_dy or -image_size[1] / 2
        pages = round(min(3.0, max(0.25, abs(dy) / max(1, image_size[1]))), 2)
        return Plan(calls=[("act", {"action": {"op": "scroll", "direction": "up" if dy > 0 else "down",
                                                "pages": pages}})])
    if a.kind == "drag" and platform == "desktop" and None not in (a.x, a.y, a.x2, a.y2):
        return Plan(calls=[("act", {"action": {"op": "drag", "x": round(a.x / sx, 1), "y": round(a.y / sy, 1),
                                                "to_x": round(a.x2 / sx, 1), "to_y": round(a.y2 / sy, 1)}})])
    if a.kind == "navigate" and platform == "web" and a.text:
        return Plan(calls=[("open", {"destination": a.text})])
    if a.kind == "back" and platform == "web":
        return Plan(calls=[("act", {"action": {"op": "back"}})])
    if a.kind in ("wait", "screenshot", "move"):
        return Plan()
    if a.kind == "terminate":
        if a.status == "failure":
            return Plan(done={"blocked": a.text or "the model could not complete the task"})
        return Plan(done={"answered": a.text} if a.text else {"completed": True})
    if a.kind == "ask":
        return Plan(done={"blocked": f"needs the user: {a.text or 'a question'}"})
    return Plan(unsupported=f"{a.kind} is not available here")


def elements_of(payload: Any, limit: int) -> list[dict]:
    """(ref, role, label) of the elements a receipt lists, for grounded mode and web point resolution."""
    out: dict[str, dict] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            ref = node.get("ref")
            label = next((node[k] for k in ("label", "name", "text", "title")
                          if isinstance(node.get(k), str) and node[k].strip()), None)
            if isinstance(ref, str) and label and ref not in out:
                out[ref] = {"ref": ref, "role": str(node.get("role") or node.get("kind") or ""),
                            "label": label.strip()[:80]}
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(payload)
    return list(out.values())[:limit]


def crop_box(receipt: Receipt) -> list[float] | None:
    """Viewport box [x, y, w, h] of a ref crop, from the screenshot receipt's coordinate frame."""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    frame = data.get("coordinate_frame") if isinstance(data.get("coordinate_frame"), dict) else {}
    off = frame.get("capture_offset")
    image = data.get("image") or {}
    size = image.get("source_size") or frame.get("viewport")
    if isinstance(off, list) and isinstance(size, list) and len(off) == 2 and len(size) == 2:
        return [float(off[0]), float(off[1]), float(size[0]), float(size[1])]
    return None


def pick_element(x: float, y: float, boxes: dict[str, list[float]]) -> str | None:
    """The smallest box holding the point."""
    hits = [(b[2] * b[3], ref) for ref, b in boxes.items() if b[0] <= x <= b[0] + b[2] and b[1] <= y <= b[1] + b[3]]
    return min(hits)[1] if hits else None


class CuaSession:
    def __init__(self, client: Any, provider: Any, goal: str, platform: str, limits: Limits, trace: Trace, *,
                 family: str, desktop_os: str = "macos", grounded: bool = False, max_side: int = 1280,
                 max_elements: int = 60, canvas: str = "") -> None:
        self.client, self.provider, self.goal = client, provider, goal
        self.canvas = parse_canvas(canvas)
        self.platform, self.desktop_os = platform, desktop_os
        self.limits, self.trace = limits, trace
        self.family, self.grounded = family, grounded
        self.max_side, self.max_elements = max_side, max_elements
        self.history: list[str] = []
        self.last_payload: Any = None
        self.box_cache: dict[tuple[str, Any], dict[str, list[float]]] = {}
        self.result = SessionResult(outcome="running", arm=f"cua-{family}{'-grounded' if grounded else ''}")

    async def call(self, name: str, args: dict[str, Any]) -> Receipt:
        receipt = await self.client.call(name, args)
        self.result.calls += 1
        if not receipt.ok:
            self.result.error_calls += 1
            code = receipt.error_code or "error"
            self.result.errors_by_code[code] = self.result.errors_by_code.get(code, 0) + 1
        elif name != "screenshot":
            self.last_payload = receipt.payload
        self.trace.write("call", name=name, args=args, ok=receipt.ok, error=receipt.error_code,
                         receipt=receipt.text[:2000] if name != "screenshot" else receipt.text[:400])
        return receipt

    async def element_at(self, x: float, y: float, frame_scale: tuple[float, float]) -> str | None:
        """Web: the element under an image point (image px -> CSS px via the screenshot's scale)."""
        cx, cy = x / (frame_scale[0] or 1), y / (frame_scale[1] or 1)
        key = (getattr(self, "surface", ""), getattr(self, "revision", None))
        boxes = self.box_cache.get(key)
        if boxes is None:
            boxes = {}
            for el in elements_of(self.last_payload, self.max_elements):
                r = await self.call("screenshot", {"ref": el["ref"], "max_side": 64})
                if r.ok and (b := crop_box(r)):
                    boxes[el["ref"]] = b
            self.box_cache[key] = boxes
        return pick_element(cx, cy, boxes)

    async def run(self) -> SessionResult:
        started = time.monotonic()
        try:
            await self._loop(started)
        except ProviderError as exc:
            self.result.outcome, self.result.error = "model_error", str(exc)
        except GrounderError as exc:
            self.result.outcome, self.result.error = "tool_error", str(exc)
        self.result.wall_seconds = round(time.monotonic() - started, 2)
        return self.result

    async def _loop(self, started: float) -> None:
        snap = await self.call("snapshot", {})
        self.surface, self.revision = snap.surface, snap.revision
        note = ""
        while self.result.turns < self.limits.max_turns:
            if time.monotonic() - started > self.limits.max_wall_seconds:
                self.result.outcome = "wall_cap"
                return
            shot = await self.call("screenshot", {"max_side": self.max_side})
            if not shot.ok or not shot.images:
                self.result.outcome, self.result.error = "tool_error", f"screenshot failed: {shot.error_detail}"
                return
            data = shot.data if isinstance(shot.data, dict) else {}
            image = data.get("image") or {}
            size = tuple(image.get("size") or (1280, 800))
            scale = tuple(image.get("scale") or (1.0, 1.0))
            mime, b64 = shot.images[-1]
            png, mime, frame = await asyncio.to_thread(prepare_image, self.family, base64.b64decode(b64),
                                                   self.canvas)
            b64 = base64.b64encode(png).decode()
            elements = elements_of(self.last_payload, self.max_elements) if self.grounded else None
            history = self.history + ([note] if note else [])
            messages, tools = build_messages(self.family, self.goal, history, f"data:{mime};base64,{b64}",
                                             platform={"macos": "mac", "windows": "win"}.get(self.desktop_os, "web")
                                             if self.platform == "desktop" else "web", elements=elements)
            turn = await asyncio.to_thread(self.provider.complete, messages, tools)
            self.result.turns += 1
            u = turn.usage
            self.result.prompt_tokens += u.prompt_tokens
            self.result.prefill_tokens += u.prefill_tokens
            self.result.generated_tokens += u.generated_tokens
            self.result.prefill_ms += u.prefill_ms
            self.result.decode_ms += u.decode_ms
            actions = focus_typing(parse_on_frame(self.family, turn.content, frame))
            self.trace.write("model", turn=self.result.turns, text=turn.content[-3000:],
                             actions=[a.to_dict() for a in actions], usage=u.__dict__)
            self.result.steps.append({"turn": self.result.turns, "actions": [a.to_dict() for a in actions],
                                      "wall_ms": u.wall_ms})
            note = ""
            acted = False
            for a in actions[:5]:
                if acted and self.platform == "desktop" and a.kind in COORDINATE_OPS and not a.ref:
                    break  # click_at is one-shot per screenshot: the model sees the new screen before the next point
                if a.kind == "invalid":
                    self.result.invalid_calls += 1
                    note = "(your last reply had no valid tool call)"
                    break
                plan = plan_action(a, self.platform, self.desktop_os, size, scale)  # type: ignore[arg-type]
                if plan.done is not None:
                    await self.call("done", {"result": plan.done})
                    self.result.done_called, self.result.done_args = True, {"result": plan.done}
                    self.result.answer = plan.done
                    self.result.outcome = "done"
                    return
                if plan.unsupported:
                    note = f"(not done: {plan.unsupported})"
                    break
                if plan.resolve_point:
                    x, y, kind = plan.resolve_point
                    ref = await self.element_at(x, y, scale)  # type: ignore[arg-type]
                    if not ref:
                        note = f"(nothing clickable at ({round(x)}, {round(y)}))"
                        break
                    plan.calls = [("act", {"action": {"op": "click", "ref": ref}})]
                for name, args in plan.calls:
                    r = await self.call(name, args)
                    self.surface, self.revision = r.surface or self.surface, r.revision or self.revision
                    if not r.ok:
                        note = f"(failed: {r.error_code} {r.error_detail[:120]})"
                        break
                self.history.append(_summary(a))
                acted = True
                if note:
                    break
        self.result.outcome = "turn_cap"


def focus_typing(actions: list[Action]) -> list[Action]:
    """A type that names a point (Fara's harness) clicks there first; (0, 0) means "type at the caret"."""
    out: list[Action] = []
    for a in actions:
        if a.kind == "type" and not a.ref and a.x is not None and a.y is not None and (a.x > 1 or a.y > 1):
            out.append(Action("click", x=a.x, y=a.y))
        out.append(a)
    return out


def _summary(a: Action) -> str:
    if a.kind == "type":
        return f'Type "{(a.text or "")[:60]}"'
    if a.kind == "key":
        return "Press " + "+".join(a.keys)
    if a.ref:
        return f"{a.kind.replace('_', ' ').capitalize()} element {a.ref}"
    if a.x is not None:
        return f"{a.kind.replace('_', ' ').capitalize()} at ({round(a.x)}, {round(a.y or 0)})"
    return a.kind.capitalize() + (f" {a.text}" if a.text else "")


def describe_actions(actions: list[Action]) -> str:
    return json.dumps([a.to_dict() for a in actions])
