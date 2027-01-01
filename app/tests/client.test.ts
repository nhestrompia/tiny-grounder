// Protocol client against the mock engine over a real local WebSocket.
import { test } from "node:test";
import assert from "node:assert/strict";
import { WebSocketServer } from "ws";
import { EngineClient } from "../src/lib/client.ts";
import type { ConnState } from "../src/lib/client.ts";
import type { EngineEvent } from "../src/lib/protocol.ts";
// @ts-ignore plain JS
import { startMockServer } from "../mock-engine/server.mjs";

function waitFor<T>(get: () => T | undefined, ms = 3000): Promise<T> {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    const tick = () => {
      const v = get();
      if (v !== undefined && v !== false) return resolve(v);
      if (Date.now() - t0 > ms) return reject(new Error("timeout"));
      setTimeout(tick, 10);
    };
    tick();
  });
}

function harness(endpoint: () => Promise<{ url: string; token?: string } | null>) {
  const events: EngineEvent[] = [];
  const conns: Array<[ConnState, string | undefined]> = [];
  const client = new EngineClient({
    resolve: endpoint,
    onEvent: (e) => events.push(e),
    onConn: (s, i) => conns.push([s, i]),
    backoff: [20, 100],
    helloTimeoutMs: 300,
  });
  return { client, events, conns };
}

test("connects, handshakes and replays boot", async () => {
  const srv = await startMockServer({ speed: 50 });
  const h = harness(async () => ({ url: `ws://127.0.0.1:${srv.port}/`, token: srv.token }));
  h.client.start();
  await waitFor(() => h.events.find((e) => e.type === "state" && e.phase === "idle"));
  assert.equal(h.events[0].type, "hello");
  assert.equal(h.client.connState, "open");
  assert.equal(h.client.engineVersion, "mock-0.1");
  assert.ok(h.events.some((e) => e.type === "setup" && e.item === "model.tinyasr"));
  h.client.stop();
  await srv.close();
});

test("commands drive a full task: listen → plan → ask → answer → done", async () => {
  const srv = await startMockServer({ speed: 50 });
  const h = harness(async () => ({ url: `ws://127.0.0.1:${srv.port}/`, token: srv.token }));
  h.client.start();
  await waitFor(() => h.client.connState === "open");
  assert.equal(h.client.send({ type: "listen", on: true }), true);
  const ask = await waitFor(() => h.events.find((e) => e.type === "ask"));
  assert.ok(ask.type === "ask" && ask.options.includes("Groceries"));
  assert.ok(h.events.some((e) => e.type === "plan" && e.steps.length === 3));
  assert.ok(h.events.some((e) => e.type === "partial"));
  assert.ok(h.events.some((e) => e.type === "level"));
  h.client.send({ type: "answer", id: ask.type === "ask" ? ask.id : "", option: "Groceries" });
  const done = await waitFor(() => h.events.find((e) => e.type === "done"));
  assert.ok(done.type === "done" && done.verified);
  const engine = [...srv.engines][0];
  assert.deepEqual(
    engine.commands.map((c: { type: string }) => c.type),
    ["listen", "answer"],
  );
  h.client.stop();
  await srv.close();
});

test("stop cancels the task and settings round-trip", async () => {
  const srv = await startMockServer({ speed: 50 });
  const h = harness(async () => ({ url: `ws://127.0.0.1:${srv.port}/`, token: srv.token }));
  h.client.start();
  await waitFor(() => h.client.connState === "open");
  h.client.send({ type: "listen", on: true });
  await waitFor(() => h.events.find((e) => e.type === "plan"));
  h.client.send({ type: "stop" });
  const d = await waitFor(() => h.events.find((e) => e.type === "done"));
  assert.ok(d.type === "done" && d.summary === "Stopped." && !d.verified);
  h.client.send({ type: "settings", set: { voice_replies: true } });
  const st = await waitFor(() => h.events.find((e) => e.type === "settings"));
  assert.ok(st.type === "settings" && st.values.voice_replies === true);
  h.client.stop();
  await srv.close();
});

test("reconnects after the engine restarts on a new port, and replays a queued listen", async () => {
  let srv = await startMockServer({ speed: 50 });
  let ep = { url: `ws://127.0.0.1:${srv.port}/`, token: srv.token as string };
  const h = harness(async () => ep);
  h.client.start();
  await waitFor(() => h.client.connState === "open");
  await srv.close();
  await waitFor(() => h.client.connState === "closed");
  // Offline: stop is dropped, listen is queued.
  assert.equal(h.client.send({ type: "stop" }), false);
  assert.equal(h.client.send({ type: "listen", on: true }), false);
  srv = await startMockServer({ speed: 50 });
  ep = { url: `ws://127.0.0.1:${srv.port}/`, token: srv.token };
  await waitFor(() => h.client.connState === "open");
  const engine = await waitFor(() => [...srv.engines][0]);
  await waitFor(() => engine.commands.length > 0);
  assert.deepEqual(engine.commands.map((c: { type: string }) => c.type), ["listen"]);
  h.client.stop();
  await srv.close();
});

test("wrong token never reaches open", async () => {
  const srv = await startMockServer({ speed: 50 });
  const h = harness(async () => ({ url: `ws://127.0.0.1:${srv.port}/`, token: "nope" }));
  h.client.start();
  await new Promise((r) => setTimeout(r, 250));
  assert.notEqual(h.client.connState, "open");
  assert.ok(h.conns.filter(([s]) => s === "closed").length >= 2, "keeps retrying");
  assert.equal(h.events.length, 0);
  h.client.stop();
  await srv.close();
});

test("no engine.json: stays closed and retries", async () => {
  let calls = 0;
  const h = harness(async () => {
    calls++;
    return null;
  });
  h.client.start();
  await new Promise((r) => setTimeout(r, 200));
  assert.equal(h.client.connState, "closed");
  assert.ok(calls >= 2);
  h.client.stop();
});

test("protocol mismatch stops with incompatible", async () => {
  const wss = new WebSocketServer({ host: "127.0.0.1", port: 0 });
  wss.on("connection", (ws) => ws.send(JSON.stringify({ type: "hello", protocol: 2, engine_version: "9" })));
  await new Promise((r) => wss.on("listening", r));
  const port = (wss.address() as { port: number }).port;
  const h = harness(async () => ({ url: `ws://127.0.0.1:${port}/` }));
  h.client.start();
  await waitFor(() => h.client.connState === "incompatible");
  assert.match(h.conns.at(-1)?.[1] ?? "", /protocol 2/);
  h.client.stop();
  await new Promise((r) => wss.close(r));
});

test("a server that never says hello is dropped and retried", async () => {
  let conns = 0;
  const wss = new WebSocketServer({ host: "127.0.0.1", port: 0 });
  wss.on("connection", () => conns++);
  await new Promise((r) => wss.on("listening", r));
  const port = (wss.address() as { port: number }).port;
  const h = harness(async () => ({ url: `ws://127.0.0.1:${port}/` }));
  h.client.start();
  await waitFor(() => conns >= 2, 3000);
  assert.notEqual(h.client.connState, "open");
  h.client.stop();
  for (const c of wss.clients) c.terminate();
  await new Promise((r) => wss.close(r));
});
