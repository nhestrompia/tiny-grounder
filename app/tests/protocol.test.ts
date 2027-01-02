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
    detail: undefined,
    guide: undefined,
    bytes: undefined,
    total: undefined,
  });
  const dl = parseEvent('{"type":"setup","item":"model.e4b","status":"downloading","progress":0.24,"bytes":1200000000,"total":5000000000}');
  assert.ok(dl?.type === "setup" && dl.bytes === 1.2e9 && dl.total === 5e9, "download bytes are kept");
  const done = parseEvent('{"type":"done","summary":"s","verified":"yes","answer":""}');
  assert.deepEqual(done, { type: "done", summary: "s", verified: false, answer: undefined, outcome: undefined });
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

test("frames copied from docs/voice-engine-protocol.md parse with their fields", () => {
  const hello = parseEvent('{"type":"hello","protocol":1,"engine_version":"0.1.0","settings":{"target":"local","mic_device":null,"voice_replies":false,"learn":true},"model":null}');
  assert.ok(hello?.type === "hello" && hello.settings?.target === "local" && hello.model === null);
  const plan = parseEvent('{"type":"plan","rid":1,"steps":[{"id":"s1","label":"Open bing.com/search?q=weather+lisbon","status":"pending"}]}');
  assert.ok(plan?.type === "plan" && plan.steps[0].status === "pending");
  const step = parseEvent('{"type":"step","rid":1,"id":"s2","status":"done","evidence":"15°","verified":true}');
  assert.ok(step?.type === "step" && step.evidence === "15°");
  const done = parseEvent('{"type":"done","rid":1,"summary":"15°","answer":"15°","verified":true,"outcome":"done-verified","ms":5840,"paths":["url"]}');
  assert.ok(done?.type === "done" && done.outcome === "done-verified" && done.answer === "15°");
  const ask = parseEvent('{"type":"ask","id":"a1","question":"Did you mean \'Notifications\'?","options":["Yes","No"]}');
  assert.ok(ask?.type === "ask" && ask.options.length === 2);
  const setup = parseEvent('{"type":"setup","item":"permission.accessibility","status":"denied","progress":null,"guide":"System Settings > Privacy & Security > Accessibility"}');
  assert.ok(setup?.type === "setup" && setup.progress === undefined && setup.guide?.includes("Accessibility"));
  const settings = parseEvent('{"type":"settings","values":{"target":"win-vm"},"options":{"target":["local","mac-vm","win-vm"],"mic_device":[null,"USB"]}}');
  assert.ok(settings?.type === "settings" && settings.options?.mic_device?.[0] === null);
  const err = parseEvent('{"type":"error","code":"target_refused","message":"the local target is disabled","command":"settings"}');
  assert.ok(err?.type === "error" && err.code === "target_refused");
});
