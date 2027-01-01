import { test } from "node:test";
import assert from "node:assert/strict";
import { DoubleEsc, HOLD_MS, HotkeyGesture } from "../src/lib/keys.ts";
import type { HotkeyAction } from "../src/lib/keys.ts";
import { accelFromEvent, accelLabel } from "../src/lib/accel.ts";

function fakeTimers() {
  let fn: (() => void) | null = null;
  return {
    set: (f: () => void, _ms: number) => {
      fn = f;
      return 1 as unknown as ReturnType<typeof setTimeout>;
    },
    clear: () => {
      fn = null;
    },
    fire: () => fn?.(),
  };
}

test("tap toggles, hold is push-to-talk, key repeat is ignored", () => {
  const out: HotkeyAction[] = [];
  const t = fakeTimers();
  const g = new HotkeyGesture((a) => out.push(a), t.set, t.clear);
  g.pressed(0);
  g.released(100);
  assert.deepEqual(out, [{ kind: "toggle" }]);
  out.length = 0;
  g.pressed(0);
  g.pressed(50); // OS key repeat
  t.fire(); // HOLD_MS passed
  g.released(HOLD_MS + 500);
  assert.deepEqual(out, [
    { kind: "ptt", down: true },
    { kind: "ptt", down: false },
  ]);
  g.released(999); // stray release
  assert.equal(out.length, 2);
});

test("Esc Esc within 1 s stops; slower presses do not", () => {
  const d = new DoubleEsc();
  assert.equal(d.press(0), false);
  assert.equal(d.press(900), true);
  assert.equal(d.press(1000), false, "a third press starts over");
  assert.equal(d.press(2500), false);
  assert.equal(d.press(3400), true);
});

const ev = (code: string, m: Partial<Record<"altKey" | "ctrlKey" | "metaKey" | "shiftKey", boolean>> = {}) => ({
  key: "",
  code,
  altKey: false,
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
  ...m,
});

test("accelerators from key events", () => {
  assert.equal(accelFromEvent(ev("Space", { altKey: true })), "Alt+Space");
  assert.equal(accelFromEvent(ev("Space", { altKey: true, ctrlKey: true })), "Control+Alt+Space");
  assert.equal(accelFromEvent(ev("KeyK", { metaKey: true, shiftKey: true })), "Shift+Super+K");
  assert.equal(accelFromEvent(ev("Space")), null, "needs a modifier");
  assert.equal(accelFromEvent(ev("Space", { shiftKey: true })), null, "shift alone would eat typing");
  assert.equal(accelFromEvent(ev("AltLeft", { altKey: true })), null);
  assert.equal(accelFromEvent(ev("NumpadEnter", { altKey: true })), null);
});

test("hotkey labels per OS", () => {
  assert.equal(accelLabel("Alt+Space", true), "⌥Space");
  assert.equal(accelLabel("Control+Alt+Space", true), "⌃⌥Space");
  assert.equal(accelLabel("Control+Alt+Space", false), "Ctrl+Alt+Space");
  assert.equal(accelLabel("Shift+Super+K", false), "Shift+Win+K");
});
