// WebSocket client for the engine: hello handshake, reconnect with backoff, command queue while offline.
// Works in the Tauri webview, a plain browser and Node >= 22 (global WebSocket).

import { encodeCommand, parseEvent, PROTOCOL_VERSION } from "./protocol.ts";
import type { EngineCommand, EngineEvent } from "./protocol.ts";

export interface Endpoint {
  url: string; // ws://127.0.0.1:<port>/...
  token?: string;
}

export type ConnState = "connecting" | "open" | "closed" | "incompatible";

export interface ClientOptions {
  /** Called before every (re)connect; lets the app re-read engine.json after an engine restart. */
  resolve: () => Promise<Endpoint | null>;
  onEvent: (ev: EngineEvent) => void;
  onConn?: (state: ConnState, info?: string) => void;
  /** Backoff in ms: min, max. */
  backoff?: [number, number];
  /** Give up waiting for hello after this many ms and reconnect. */
  helloTimeoutMs?: number;
  socketFactory?: (url: string) => WebSocket;
}

/** Only these commands are worth replaying after a reconnect; a stale stop or answer must not fire late. */
const QUEUEABLE = new Set<EngineCommand["type"]>(["settings", "listen"]);

export class EngineClient {
  private ws: WebSocket | null = null;
  private opts: Required<Omit<ClientOptions, "onConn" | "socketFactory">> & Pick<ClientOptions, "onConn" | "socketFactory">;
  private state: ConnState = "closed";
  private attempt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private helloTimer: ReturnType<typeof setTimeout> | null = null;
  private queue: EngineCommand[] = [];
  private stopped = false;
  engineVersion: string | null = null;

  constructor(opts: ClientOptions) {
    this.opts = { backoff: [250, 5000], helloTimeoutMs: 3000, ...opts };
  }

  get connState(): ConnState {
    return this.state;
  }

  start(): void {
    this.stopped = false;
    void this.connect();
  }

  stop(): void {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    if (this.helloTimer) clearTimeout(this.helloTimer);
    this.timer = this.helloTimer = null;
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      ws.onclose = null;
      ws.close();
    }
    this.setState("closed");
  }

  /** Send now if the handshake is done; otherwise queue settings/listen and drop the rest. Returns whether sent. */
  send(cmd: EngineCommand): boolean {
    if (this.state === "open" && this.ws && this.ws.readyState === 1) {
      this.ws.send(encodeCommand(cmd));
      return true;
    }
    if (QUEUEABLE.has(cmd.type)) {
      // Keep only the latest listen.
      if (cmd.type === "listen") this.queue = this.queue.filter((c) => c.type !== "listen");
      this.queue.push(cmd);
    }
    return false;
  }

  private setState(s: ConnState, info?: string): void {
    if (this.state === s && !info) return;
    this.state = s;
    this.opts.onConn?.(s, info);
  }

  private async connect(): Promise<void> {
    if (this.stopped) return;
    this.setState("connecting");
    let ep: Endpoint | null = null;
    try {
      ep = await this.opts.resolve();
    } catch {
      ep = null;
    }
    if (this.stopped) return;
    if (!ep) return this.retry("engine not running");
    const url = ep.token ? `${ep.url}${ep.url.includes("?") ? "&" : "?"}token=${encodeURIComponent(ep.token)}` : ep.url;
    let ws: WebSocket;
    try {
      ws = this.opts.socketFactory ? this.opts.socketFactory(url) : new WebSocket(url);
    } catch (e) {
      return this.retry(String(e));
    }
    this.ws = ws;
    this.helloTimer = setTimeout(() => {
      // No hello: not our engine, or it hung. Drop and retry.
      ws.close();
    }, this.opts.helloTimeoutMs);
    ws.onmessage = (m) => {
      const ev = parseEvent(typeof m.data === "string" ? m.data : String(m.data));
      if (!ev) return;
      if (ev.type === "hello") {
        if (this.helloTimer) clearTimeout(this.helloTimer);
        this.helloTimer = null;
        if (ev.protocol !== PROTOCOL_VERSION) {
          this.setState("incompatible", `engine speaks protocol ${ev.protocol}, app speaks ${PROTOCOL_VERSION}`);
          this.stopped = true;
          ws.onclose = null;
          ws.close();
          return;
        }
        this.engineVersion = ev.engine_version;
        this.attempt = 0;
        this.setState("open");
        const q = this.queue;
        this.queue = [];
        for (const c of q) ws.send(encodeCommand(c));
      }
      if (this.state === "open" || ev.type === "hello") this.opts.onEvent(ev);
    };
    let failed = false;
    const fail = (why: string) => {
      if (failed) return;
      failed = true;
      if (this.helloTimer) clearTimeout(this.helloTimer);
      this.helloTimer = null;
      if (this.ws === ws) this.ws = null;
      ws.onclose = ws.onerror = ws.onmessage = null;
      try {
        ws.close();
      } catch {
        /* already closed */
      }
      this.retry(why);
    };
    ws.onclose = () => fail("connection closed");
    // Some engines (WebKit on a blocked port) report an error and never a close.
    ws.onerror = () => fail("connection failed");
  }

  private retry(info: string): void {
    if (this.stopped) return;
    this.setState("closed", info);
    const [min, max] = this.opts.backoff;
    const delay = Math.min(max, min * 2 ** this.attempt);
    this.attempt = Math.min(this.attempt + 1, 10);
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.connect(), delay);
  }
}
