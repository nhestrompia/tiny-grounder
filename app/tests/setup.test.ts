import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { initialState, reduce, resultText } from "../src/lib/store.ts";
import type { IslandState } from "../src/lib/store.ts";
import type { EngineEvent } from "../src/lib/protocol.ts";
import { parseEvent } from "../src/lib/protocol.ts";
import { MockEngine } from "../mock-engine/replay.mjs";
import { fmtBytes, fmtEta, HELLO_TIMEOUT_MS, RateMeter, setupView, STALL_TIMEOUT_MS } from "../src/lib/setupPhase.ts";
import { errorText } from "../src/lib/errors.ts";
import { missingCount, permErrorsAfterStatus, permRows, permRowsHtml } from "../src/lib/perms.ts";
import type { PermStatus } from "../src/lib/perms.ts";

const session = readFileSync(new URL("../mock-engine/sessions/demo.jsonl", import.meta.url), "utf8");

async function stateAt(section: string, mark: string): Promise<IslandState> {
  let s: IslandState = { ...initialState(), conn: "mock" };
  const eng = new MockEngine(session, {
    emit: (ev) => {
      const parsed = parseEvent(JSON.stringify(ev));
      assert.ok(parsed, `invalid frame ${JSON.stringify(ev)}`);
      s = reduce(s, parsed as EngineEvent, 0);
    },
  });
  await eng.seek(section, mark);
  return s;
}

const running = { state: "running", exits: 0 };

test("setup: each phase from the mock engine says what is happening and only Ready unlocks", async () => {
  const at = async (mark: string) => setupView(await stateAt("setup", mark), { health: running, waitedMs: 1000 });
  assert.equal((await at("checking")).line, "Checking models…");
  assert.equal((await at("checking")).ready, false);
  const dl = await at("downloading");
  assert.equal(dl.line, "Downloading Gemma 4 E4B — 1.2 GB of 5.0 GB");
  assert.equal(dl.ready, false);
  assert.deepEqual(
    dl.models.map((m) => [m.name, m.size, m.state, m.label]),
    [
      ["Gemma 4 E4B", "5.0 GB", "downloading", "24%"],
      ["TinyASR", "210 MB", "present", "On this computer"],
      ["Voice detection", "2 MB", "present", "On this computer"],
      ["Turn detection", "90 MB", "present", "On this computer"],
    ],
  );
  assert.ok(dl.progress! > 0.27 && dl.progress! < 0.29, `bytes-weighted progress ${dl.progress}`);
  const loading = await at("loading");
  assert.equal(loading.line, "Loading the planner model…");
  assert.equal(loading.ready, false, "downloaded files alone do not unlock Continue");
  const speech = await at("speech");
  assert.equal(speech.line, "Starting speech…");
  assert.equal(speech.ready, false);
  const target = await at("target");
  assert.equal(target.line, "Connecting to the computer…");
  assert.equal(target.ready, false);
  const ready = await at("ready");
  assert.equal(ready.line, "Ready");
  assert.equal(ready.ready, true, "connected operational engine with all services and models");
});

test("setup: ready requires connected operational readiness, not phase files or a stale hello", async () => {
  const base = await stateAt("setup", "ready");
  assert.equal(base.phase, "idle");
  assert.equal(base.setup.llm.status, "ok");
  assert.equal(base.setup.speech.status, "ok");
  assert.equal(base.setup.target.status, "ok");
  assert.equal(setupView(base, { health: running, waitedMs: 1000 }).ready, true);

  const partial = { ...base, setup: { ...base.setup } };
  delete partial.setup["model.smart-turn"];
  const pv = setupView(partial, { health: running, waitedMs: 1000 });
  assert.equal(pv.ready, false, "a partial model list is not ready");
  assert.equal(pv.line, "Checking models…");

  const starting = { ...base, phase: "starting" as const, detail: "target" };
  assert.equal(setupView(starting, { health: running, waitedMs: 1000 }).ready, false);

  const stale = { ...base, conn: "closed" as const };
  const staleView = setupView(stale, { health: running, waitedMs: 1000 });
  assert.equal(staleView.ready, false, "a prior hello does not keep disconnected setup ready");
  assert.equal(staleView.failure?.message, "The engine disconnected.");
  assert.equal(staleView.failure?.detail, "It stopped responding. Click Retry to start it again.");

  const reconnecting = { ...base, conn: "connecting" as const };
  assert.equal(setupView(reconnecting, { health: running, waitedMs: 1000 }).failure, undefined);
  assert.equal(setupView(reconnecting, { health: running, waitedMs: 1000 }).line, "Reconnecting to the engine…");
  assert.equal(setupView(reconnecting, { health: running, waitedMs: HELLO_TIMEOUT_MS }).failure?.message, "The engine stopped responding.");

  const errored = { ...base, phase: "error" as const, detail: "RuntimeError: speech helper exited" };
  const ev = setupView(errored, { health: running, waitedMs: 1000 });
  assert.equal(ev.ready, false);
  assert.equal(ev.failure?.message, "The engine couldn’t start.");
  assert.match(ev.failure?.detail ?? "", /speech helper exited/);
});

test("setup: llm, speech and target startup failures are actionable with detail", async () => {
  const base = await stateAt("setup", "ready");
  const withItem = (item: string, status: string, detail: string): IslandState => ({
    ...base,
    setup: { ...base.setup, [item]: { ...base.setup[item], item, status, detail } },
  });
  const cases: Array<[IslandState, string, string]> = [
    [withItem("llm", "failed", "llama-server exited with 1"), "The model server didn’t start.", "llama-server exited with 1"],
    [withItem("speech", "failed", "tinyasr helper is not ready"), "Speech didn’t start.", "tinyasr helper is not ready"],
    [withItem("target", "failed", "ConnectionRefusedError: refused"), "Couldn’t connect to the computer.", "ConnectionRefusedError: refused"],
    [withItem("target", "busy", "The test VM is busy (pid 42)"), "The computer is busy.", "The test VM is busy (pid 42)"],
  ];
  for (const [state, message, detail] of cases) {
    const v = setupView(state, { health: running, waitedMs: 1000 });
    assert.equal(v.ready, false);
    assert.equal(v.failure?.message, message);
    assert.equal(v.failure?.detail, detail);
  }
});

test("setup: a connected startup with no progress is reported as stalled with Retry", async () => {
  const base = await stateAt("setup", "loading");
  const waiting = setupView(base, { health: running, waitedMs: 2000, stalledMs: 2000 });
  assert.equal(waiting.failure, undefined);
  assert.equal(waiting.ready, false);
  const stalled = setupView(base, { health: running, waitedMs: STALL_TIMEOUT_MS, stalledMs: STALL_TIMEOUT_MS });
  assert.equal(stalled.ready, false);
  assert.equal(stalled.failure?.message, "The engine stopped making progress.");
  assert.equal(stalled.failure?.detail, "Loading the planner model…");
});

test("setup: download rate gives an ETA", async () => {
  const s = await stateAt("setup", "downloading-eta");
  const rates = new RateMeter();
  rates.add("model.e4b", 1_200_000_000, 0);
  rates.add("model.e4b", 1_230_000_000, 1000);
  rates.add("model.e4b", 1_260_000_000, 2000);
  assert.equal(rates.rate("model.e4b"), 30_000_000);
  const v = setupView(s, { health: running, waitedMs: 3000, rates });
  assert.equal(v.line, "Downloading Gemma 4 E4B — 1.3 GB of 5.0 GB, about 2 min left");
  rates.add("model.e4b", 10, 3000); // a restarted download resets the window
  assert.equal(rates.rate("model.e4b"), 0);
});

test("setup: engine failures and the 20 s hello timeout", () => {
  const offline: IslandState = { ...initialState(), conn: "closed" };
  assert.equal(setupView(offline, { health: running, waitedMs: 1000 }).line, "Starting the engine…");
  const crashed = setupView(offline, {
    health: { state: "failed", exits: 3, last_error: "ModuleNotFoundError: No module named 'sounddevice'" },
    waitedMs: 1000,
  });
  assert.equal(crashed.failure?.message, "The engine stopped:");
  assert.equal(crashed.failure?.detail, "ModuleNotFoundError: No module named 'sounddevice'");
  assert.equal(crashed.ready, false);
  const restarting = setupView(offline, { health: { state: "running", exits: 1, last_error: "boom" }, waitedMs: 1000 });
  assert.ok(restarting.failure, "an exit is shown at once, not after the timeout");
  const silent = setupView(offline, { health: { state: "running", exits: 0 }, waitedMs: HELLO_TIMEOUT_MS });
  assert.equal(silent.failure?.message, "The engine hasn’t answered in 20 seconds.");
  const failedModel: IslandState = {
    ...initialState(),
    conn: "open",
    engineVersion: "1",
    setup: { "model.e4b": { item: "model.e4b", status: "failed", detail: "disk full" } },
  };
  const f = setupView(failedModel, { health: running, waitedMs: 0 });
  assert.equal(f.failure?.message, "Couldn’t get Gemma 4 E4B.");
  assert.equal(f.models[0].label, "Failed");
});

test("formatting", () => {
  assert.equal(fmtBytes(5e9), "5.0 GB");
  assert.equal(fmtBytes(210e6), "210 MB");
  assert.equal(fmtEta(30), "less than a minute left");
  assert.equal(fmtEta(125), "about 2 min left");
  assert.equal(fmtEta(3 * 3600), "about 3 h left");
  assert.equal(fmtEta(0), "");
});

test("permission rows: status mapping per OS", () => {
  const mac: PermStatus = { os: "macos", microphone: "granted", accessibility: "denied", screen_recording: "restart" };
  const rows = permRows(mac);
  assert.deepEqual(
    rows.map((r) => [r.kind, r.view, r.note ?? ""]),
    [
      ["microphone", "ok", ""],
      ["accessibility", "allow", "Not working — turn Grounder Voice off and on again in Accessibility, or click Reset."],
      ["screen_recording", "restart", "Restart Grounder Voice to finish."],
    ],
  );
  assert.equal(missingCount(mac), 2);
  assert.deepEqual(rows.map((r) => !!r.reset), [false, true, false], "Reset only where a stale switch is possible");
  const scr = permRows({ ...mac, screen_recording: "denied" })[2];
  assert.equal(scr.reset, true);
  assert.match(scr.note ?? "", /Screen & System Audio Recording, or click Reset/);
  assert.equal(permRows({ ...mac, microphone: "denied" })[0].note, "Turned off in System Settings.", "mic has no Reset");
  assert.equal(permRows({ ...mac, accessibility: "not_determined" })[1].reset, undefined, "never asked: no Reset");
  assert.equal(permRows({ ...mac, screen_recording: "not_determined" })[2].note, undefined, "not asked yet: just Allow");
  const win: PermStatus = { os: "windows", microphone: "denied", accessibility: null, screen_recording: null };
  assert.deepEqual(permRows(win).map((r) => [r.kind, r.view]), [["microphone", "allow"]], "Windows: microphone only");
  assert.equal(missingCount({ ...win, microphone: "granted" }), 0);
});

test("permission errors render as safe text and persist through status polls until resolved", () => {
  const mac: PermStatus = { os: "macos", microphone: "granted", accessibility: "denied", screen_recording: "restart" };
  const rows = permRows(mac);
  const html = permRowsHtml(rows, { accessibility: '<img src=x onerror="alert(1)"> reset failed' });
  assert.match(html, /data-perm-error="accessibility"/);
  assert.match(html, /&lt;img src=x onerror=&quot;alert\(1\)&quot;&gt; reset failed/);
  assert.doesNotMatch(html, /<img src=x/);
  const errors = { accessibility: "reset failed" };
  assert.equal(permErrorsAfterStatus(errors, rows).accessibility, "reset failed", "polling keeps the error while still denied");
  const granted = permRows({ ...mac, accessibility: "granted" });
  assert.equal(permErrorsAfterStatus(errors, granted).accessibility, undefined, "a granted permission resolves the error");
  const restarting = permRows({ ...mac, accessibility: "restart" });
  assert.equal(permErrorsAfterStatus(errors, restarting).accessibility, undefined, "needing a relaunch resolves the error");
  assert.equal(errorText(new Error("  reset\n failed  ")), "reset failed");
  assert.equal(errorText(""), "Something went wrong.");
  assert.equal(errorText("x".repeat(300)).length, 240);
});

test("panel result text never shows the raw answer and uses a neutral status for an empty summary", () => {
  assert.equal(resultText({ summary: "Opened Notepad.", verified: true, answer: "front window 'Untitled - Notepad' (uia-1050430)", at: 0 }), "Opened Notepad.");
  assert.equal(resultText({ summary: "", verified: true, answer: "15°", at: 0 }), "Verified.");
  assert.equal(resultText({ summary: "   ", verified: false, answer: "raw evidence (uia-1)", at: 0 }), "Unverified.");
});
