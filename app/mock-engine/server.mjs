#!/usr/bin/env node
// Mock `grounder-voice serve`: a local WebSocket that replays a recorded session.
//
//   node mock-engine/server.mjs [--port 0] [--token T] [--session file.jsonl] [--speed 1]
//                               [--engine-json path] [--seek section:mark]
//
// Prints one line `{"port": N, "token": "..."}` on stdout once listening, and writes the same to --engine-json
// when given, in the engine.json shape the app reads.

import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { randomBytes } from "node:crypto";
import { WebSocketServer } from "ws";
import { MockEngine } from "./replay.mjs";

const here = dirname(fileURLToPath(import.meta.url));

export function startMockServer({
  port = 0,
  token = randomBytes(16).toString("hex"),
  session = join(here, "sessions", "demo.jsonl"),
  speed = 1,
  seek,
} = {}) {
  const text = readFileSync(session, "utf8");
  const wss = new WebSocketServer({ host: "127.0.0.1", port });
  const engines = new Set();
  wss.on("connection", (ws, req) => {
    const url = new URL(req.url ?? "/", "http://x");
    if (token && url.searchParams.get("token") !== token) {
      ws.close(4401, "bad token");
      return;
    }
    const engine = new MockEngine(text, {
      speed,
      emit: (ev) => ws.readyState === 1 && ws.send(JSON.stringify(ev)),
    });
    engines.add(engine);
    ws.on("message", (data) => {
      let cmd;
      try {
        cmd = JSON.parse(String(data));
      } catch {
        return;
      }
      engine.command(cmd);
      if (cmd.type === "shutdown") setTimeout(() => close(), 20);
    });
    ws.on("close", () => {
      engine.cancel();
      engines.delete(engine);
    });
    if (seek) {
      const [section, mark] = seek.split(":");
      void engine.seek(section, mark);
    } else void engine.connect();
  });
  const close = () =>
    new Promise((r) => {
      for (const e of engines) e.cancel();
      for (const c of wss.clients) c.terminate();
      wss.close(() => r());
    });
  return new Promise((resolve) => {
    wss.on("listening", () => {
      const addr = wss.address();
      resolve({ port: addr.port, token, close, engines });
    });
  });
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const args = process.argv.slice(2);
  const opt = (name, dflt) => {
    const i = args.indexOf(`--${name}`);
    return i >= 0 ? args[i + 1] : dflt;
  };
  const srv = await startMockServer({
    port: Number(opt("port", "0")),
    token: opt("token", undefined),
    session: opt("session", undefined),
    speed: Number(opt("speed", "1")),
    seek: opt("seek", undefined),
  });
  const info = { port: srv.port, token: srv.token, pid: process.pid, protocol: 1, mock: true };
  const ej = opt("engine-json", undefined);
  if (ej) {
    mkdirSync(dirname(ej), { recursive: true });
    writeFileSync(ej, JSON.stringify(info));
  }
  process.stdout.write(JSON.stringify({ port: srv.port, token: srv.token }) + "\n");
  process.on("SIGINT", () => srv.close().then(() => process.exit(0)));
  process.on("SIGTERM", () => srv.close().then(() => process.exit(0)));
}
