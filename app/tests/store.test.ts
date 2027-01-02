import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { expire, initialState, islandMode, isBusy, reduce, RESULT_MS } from "../src/lib/store.ts";
import type { IslandState } from "../src/lib/store.ts";
import type { EngineEvent } from "../src/lib/protocol.ts";
import { parseEvent } from "../src/lib/protocol.ts";
import { MockEngine } from "../mock-engine/replay.mjs";

const session = readFileSync(new URL("../mock-engine/sessions/demo.jsonl", import.meta.url), "utf8");

/** Replay the demo session up to a mark, through the real parser and reducer. */
async function stateAt(section: string, mark: string, now = 1000): Promise<IslandState> {
  let s: IslandState = { ...initialState(), conn: "mock" };
  const eng = new MockEngine(session, {
    emit: (ev) => {
      const parsed = parseEvent(JSON.stringify(ev));
      assert.ok(parsed, `mock emitted an invalid frame: ${JSON.stringify(ev)}`);
      s = reduce(s, parsed as EngineEvent, now);
    },
  });
  await eng.seek(section, mark);
  return s;
}

test("setup: boot shows permissions and downloads", async () => {
  const s = await stateAt("boot", "setup");
  assert.equal(s.setup["permission.accessibility"].status, "denied");
  assert.match(s.setup["permission.accessibility"].guide ?? "", /Accessibility/);
  assert.equal(s.setup["model.tinyasr"].progress, 0.35);
  assert.equal(s.phase, "starting");
});

test("hello carries the engine settings and model; settings replies carry options", async () => {
  const s = await stateAt("boot", "setup");
  assert.equal(s.engineSettings.target, "local");
  assert.equal(s.engineSettings.voice_replies, false);
  assert.equal(s.model, "e4b");
});

test("done keeps the outcome", () => {
  let s = initialState();
  s = reduce(s, { type: "done", summary: "Stopped.", verified: false, outcome: "stopped" }, 1);
  assert.equal(s.result?.outcome, "stopped");
});

test("widened while listening, a card once words arrive", async () => {
  const c = await stateAt("task", "collapsed");
  assert.equal(c.phase, "listening");
  assert.equal(islandMode(c), "listen");
  assert.ok(c.levels.some((l) => l > 0));
  const h = await stateAt("task", "hearing");
  assert.equal(islandMode(h), "card");
  assert.equal(islandMode({ ...h, partial: "" }), "listen", "hearing without words stays beside the notch");
  assert.equal(h.partial, "make a note that says buy");
});

test("acting shows the plan with one running step", async () => {
  const s = await stateAt("task", "acting");
  assert.equal(s.turn, "Make a note that says buy milk and eggs");
  assert.equal(s.partial, "");
  assert.deepEqual(
    s.steps.map((x) => x.status),
    ["done", "running", "pending"],
  );
  assert.equal(s.currentStepId, "2");
  assert.ok(isBusy(s));
});

test("ask, then done holds ~3 s and draws back into the notch", async () => {
  const a = await stateAt("task", "ask");
  assert.equal(a.ask?.options.length, 3);
  const d = await stateAt("task", "done", 1000);
  assert.equal(d.result?.verified, true);
  assert.equal(islandMode(d), "card");
  assert.equal(RESULT_MS, 3000);
  assert.equal(expire(d, 1000 + RESULT_MS - 1), d, "still showing");
  const later = expire(d, 1000 + RESULT_MS);
  assert.equal(later.result, undefined);
  assert.equal(islandMode({ ...later, phase: "listening" }), "listen");
  assert.equal(islandMode({ ...later, phase: "idle" }), "idle");
  assert.equal(islandMode({ ...later, phase: "starting" }), "idle");
});

test("error shows, and a new utterance clears it", async () => {
  const e = await stateAt("error", "error");
  assert.equal(e.error?.code, "blocked");
  assert.equal(islandMode(e), "card");
  const next = reduce(e, { type: "state", phase: "hearing" }, 2000);
  assert.equal(next.error, undefined);
});

test("leaving asking clears the ask; a new turn clears the old plan", () => {
  let s = initialState();
  s = reduce(s, { type: "plan", steps: [{ id: "1", label: "a" }] }, 0);
  s = reduce(s, { type: "ask", id: "q", question: "?", options: ["x"] }, 0);
  s = reduce(s, { type: "state", phase: "acting" }, 0);
  assert.equal(s.ask, undefined);
  s = reduce(s, { type: "turn", text: "again" }, 0);
  assert.equal(s.steps.length, 0);
  // A step the plan never listed still shows.
  s = reduce(s, { type: "step", id: "z", status: "running", label: "Surprise" }, 0);
  assert.equal(s.steps[0].label, "Surprise");
});
