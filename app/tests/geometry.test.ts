import { test } from "node:test";
import assert from "node:assert/strict";
import { CARD_W, EAR, islandLayout, NOTCH_R, previewGeometry, WINDOW_W, WING } from "../src/lib/geometry.ts";
import { Spring } from "../src/lib/spring.ts";

const notch = previewGeometry(new URLSearchParams("geo=notch&nw=185&nh=32"), 1512);
const flat = previewGeometry(new URLSearchParams("geo=menubar&bar=24"), 1440);
const edge = previewGeometry(new URLSearchParams("geo=edge"), 1920);

test("idle on a notched Mac is exactly the notch, with no fillets showing", () => {
  const s = islandLayout(notch, "idle", 0);
  assert.deepEqual([s.w, s.h, s.r, s.ear, s.visible], [185, 32, NOTCH_R, 0, true]);
});

test("listening widens beside the camera and keeps its height and gap", () => {
  const s = islandLayout(notch, "listen", 0);
  assert.equal(s.w, 185 + 2 * WING);
  assert.equal(s.h, 32);
  assert.equal(s.gap, 185, "the camera area stays clear");
  assert.equal(s.ear, EAR);
});

test("the card drops below the notch by its content height and fits the window", () => {
  const s = islandLayout(notch, "card", 64);
  assert.equal(s.w, CARD_W);
  assert.equal(s.h, 32 + 64);
  const wide = previewGeometry(new URLSearchParams("geo=notch&nw=420&nh=38"), 1800);
  const c = islandLayout(wide, "card", 900);
  assert.ok(c.w + 2 * c.ear <= WINDOW_W, "fillets stay inside the window");
  assert.ok(c.h <= 240, "content is capped to the window height");
});

test("no notch: hidden at rest, hangs from the menu bar or the top edge", () => {
  assert.equal(islandLayout(flat, "idle", 0).visible, false);
  assert.equal(islandLayout(flat, "idle", 0).h, 0);
  const l = islandLayout(flat, "listen", 0);
  assert.equal(l.h, 30, "a little deeper than the 24 pt menu bar so it reads as hanging");
  assert.equal(l.gap, 0);
  const pill = islandLayout(edge, "listen", 0);
  assert.deepEqual([pill.h, pill.r, pill.ear], [30, 15, 0], "Windows: a true pill, no notch fillets");
  assert.equal(islandLayout(edge, "card", 50).h, 80);
});

test("spring: critically damped, no overshoot, interruptible with velocity carried", () => {
  const s = new Spring(0);
  s.retarget(100);
  let max = 0;
  let t = 0;
  while (s.step(1 / 60)) {
    max = Math.max(max, s.value);
    t += 1 / 60;
    if (t > 3) break;
  }
  assert.ok(max <= 100.0001, `no overshoot (${max})`);
  assert.equal(s.value, 100);
  assert.ok(t > 0.2 && t < 1, `settles in ${t.toFixed(2)} s`);
  // Interrupt mid-flight: the value continues from where it is, no jump.
  const k = new Spring(0);
  k.retarget(100);
  for (let i = 0; i < 6; i++) k.step(1 / 60);
  const mid = k.value;
  const v = k.velocity;
  assert.ok(v > 0);
  k.retarget(0);
  k.step(1 / 240);
  assert.ok(Math.abs(k.value - mid) < 3, "continues from the presented value");
  assert.ok(k.value > mid, "and carries its velocity into the reversal");
});
