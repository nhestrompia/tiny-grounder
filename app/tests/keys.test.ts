import { test } from "node:test";
import assert from "node:assert/strict";
import { DoubleEsc, HotkeyGesture } from "../src/lib/keys.ts";
import type { HotkeyAction } from "../src/lib/keys.ts";
import { accelFromEvent, accelLabel, shortcutConflict } from "../src/lib/accel.ts";

test("toggle mode acts on key-down; key repeat and stray releases are ignored", () => {
  const out: HotkeyAction[] = [];
  const g = new HotkeyGesture((a) => out.push(a), () => "toggle");
  g.pressed();
  assert.deepEqual(out, [{ kind: "toggle" }], "no wait for the release");
  g.pressed(); // OS key repeat
  g.released();
  g.released(); // stray
  assert.deepEqual(out, [{ kind: "toggle" }]);
});

test("hold mode is push-to-talk, and the mode can change between presses", () => {
  const out: HotkeyAction[] = [];
  let mode: "toggle" | "hold" = "hold";
  const g = new HotkeyGesture((a) => out.push(a), () => mode);
  g.pressed();
  g.pressed();
  g.released();
  assert.deepEqual(out, [
    { kind: "ptt", down: true },
    { kind: "ptt", down: false },
  ]);
  mode = "toggle";
  g.pressed();
  g.released();
  assert.deepEqual(out.at(-1), { kind: "toggle" });
});

test("system shortcuts are refused, free ones pass", () => {
  assert.equal(shortcutConflict("Super+Space", true), "Spotlight");
  assert.equal(shortcutConflict("Control+Space", true), "Input source switching");
  assert.equal(shortcutConflict("Shift+Super+4", true), "Screenshot");
  assert.equal(shortcutConflict("Super+Shift+4", true), "Screenshot", "modifier order does not matter");
  assert.equal(shortcutConflict("Alt+Space", true), null, "the macOS default is free");
  assert.equal(shortcutConflict("Alt+Space", false), "the window menu");
  assert.equal(shortcutConflict("Alt+Control+Space", false), null, "the Windows default is free");
  assert.equal(shortcutConflict("Control+Shift+Escape", false), "Task Manager");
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
