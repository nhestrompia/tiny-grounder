import { test } from "node:test";
import assert from "node:assert/strict";
import { encodeCommand, parseEvent } from "../src/lib/protocol.ts";

test("parses every v1 engine event", () => {
  const frames: Array<[object, string]> = [
    [{ type: "hello", protocol: 1, engine_version: "0.3.0" }, "hello"],
    [{ type: "state", phase: "acting", detail: "step 2" }, "state"],
    [{ type: "partial", text: "open" }, "partial"],
    [{ type: "turn", text: "open notes" }, "turn"],
    [{ type: "plan", steps: [{ id: 1, label: "Open Notes" }] }, "plan"],
    [{ type: "step", id: "1", status: "done", label: "Open Notes", evidence: "frontmost" }, "step"],
    [{ type: "ask", id: "a", question: "Which?", options: ["A", "B"] }, "ask"],
    [{ type: "done", summary: "ok", verified: true, answer: "14°" }, "done"],
    [{ type: "error", code: "blocked", message: "no" }, "error"],
    [{ type: "level", rms: 0.4 }, "level"],
    [{ type: "setup", item: "microphone", status: "ok", progress: 1 }, "setup"],
  ];
  for (const [f, t] of frames) assert.equal(parseEvent(JSON.stringify(f))?.type, t, t);
});

test("normalizes ids, clamps numbers, drops empty answers", () => {
  const plan = parseEvent(JSON.stringify({ type: "plan", steps: [{ id: 7, label: "x" }] }));
  assert.deepEqual(plan, { type: "plan", steps: [{ id: "7", label: "x" }] });
  assert.deepEqual(parseEvent('{"type":"level","rms":3}'), { type: "level", rms: 1 });
  assert.deepEqual(parseEvent('{"type":"setup","item":"m","status":"downloading","progress":-1}'), {
    type: "setup",
    item: "m",
    status: "downloading",
    progress: 0,
  });
  const done = parseEvent('{"type":"done","summary":"s","verified":"yes","answer":""}');
  assert.deepEqual(done, { type: "done", summary: "s", verified: false, answer: undefined });
  const ask = parseEvent('{"type":"ask","id":"a","question":"q","options":["a",3,null]}');
  assert.ok(ask?.type === "ask" && ask.options.length === 1);
});

test("rejects malformed and unknown frames without throwing", () => {
  for (const raw of [
    "not json",
    "[]",
    "null",
    '{"no":"type"}',
    '{"type":"state","phase":"dancing"}',
    '{"type":"plan","steps":[{"id":1}]}',
    '{"type":"level","rms":"loud"}',
    '{"type":"future_event","x":1}',
    '{"type":"hello"}',
  ])
    assert.equal(parseEvent(raw), null, raw);
});

test("encodes commands as flat JSON", () => {
  assert.equal(encodeCommand({ type: "listen", on: true }), '{"type":"listen","on":true}');
  assert.equal(encodeCommand({ type: "answer", id: "a1", option: "B" }), '{"type":"answer","id":"a1","option":"B"}');
  assert.equal(encodeCommand({ type: "stop" }), '{"type":"stop"}');
});
