// Where island state comes from.
//
// In the app the panel window owns the one engine connection (real WebSocket, or the in-page mock with
// --mock-engine) and broadcasts state; Settings and First-run subscribe to that broadcast. In a plain browser
// (dev, Playwright) every page owns its own connection, chosen by the URL:
//   ?engine=ws://127.0.0.1:PORT&token=T      connect to a running engine or mock-engine/server.mjs
//   ?mock=1[&seek=section:mark][&speed=N]     run the mock in the page (no network at all)

import { EngineClient } from "./client.ts";
import type { EngineCommand, EngineEvent } from "./protocol.ts";
import { expire, initialState, reduce } from "./store.ts";
import type { IslandState } from "./store.ts";
import { emitTo, invoke, isTauri, listen } from "./tauri.ts";
import { MockEngine } from "../../mock-engine/replay.mjs";
import demoSession from "../../mock-engine/sessions/demo.jsonl?raw";

export type Listener = (s: IslandState) => void;

export interface Source {
  get(): IslandState;
  subscribe(fn: Listener): () => void;
  send(cmd: EngineCommand): void;
  /** Raw engine events, for the panel's own timers (e.g. the done hold). */
  onEvent?(fn: (ev: EngineEvent) => void): void;
}

export const STATE_EVENT = "island://state";
export const COMMAND_EVENT = "island://command";
export const SYNC_EVENT = "island://sync";

interface MockConfig {
  seek?: string;
  speed?: number;
  /** After seeking, keep playing in real time up to this mark (e.g. to show a download rate). */
  until?: string;
}

class OwnerSource implements Source {
  private state = initialState();
  private listeners = new Set<Listener>();
  private eventListeners = new Set<(ev: EngineEvent) => void>();
  private client: EngineClient | null = null;
  private mock: { command(c: EngineCommand): void } | null = null;
  private expireTimer: ReturnType<typeof setInterval>;

  constructor(kind: { ws: () => Promise<{ url: string; token?: string } | null> } | { mock: MockConfig }) {
    if ("mock" in kind) {
      this.set({ ...this.state, conn: "mock" });
      const engine = new MockEngine(demoSession, {
        speed: kind.mock.speed ?? 1,
        emit: (ev: unknown) => this.handle(ev as EngineEvent),
      });
      this.mock = engine;
      if (kind.mock.seek) {
        const [section, mark] = kind.mock.seek.split(":");
        const until = kind.mock.until;
        void engine.seek(section, mark).then(() => {
          if (until) void engine.play(section, { from: mark, until });
        });
      } else void engine.connect();
    } else {
      this.client = new EngineClient({
        resolve: kind.ws,
        onEvent: (ev) => this.handle(ev),
        onConn: (conn, info) => this.set({ ...this.state, conn, connInfo: info }),
      });
      this.client.start();
    }
    this.expireTimer = setInterval(() => {
      const next = expire(this.state, Date.now());
      if (next !== this.state) this.set(next);
    }, 250);
  }

  private handle(ev: EngineEvent): void {
    this.set(reduce(this.state, ev, Date.now()));
    for (const fn of this.eventListeners) fn(ev);
  }

  private set(s: IslandState): void {
    this.state = s;
    for (const fn of this.listeners) fn(s);
  }

  get(): IslandState {
    return this.state;
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    fn(this.state);
    return () => this.listeners.delete(fn);
  }

  onEvent(fn: (ev: EngineEvent) => void): void {
    this.eventListeners.add(fn);
  }

  send(cmd: EngineCommand): void {
    if (this.mock) this.mock.command(cmd);
    else this.client?.send(cmd);
  }

  dispose(): void {
    clearInterval(this.expireTimer);
    this.client?.stop();
  }
}

/** Mirrors the panel's state in the Settings and First-run windows. */
class RemoteSource implements Source {
  private state = initialState();
  private listeners = new Set<Listener>();

  constructor() {
    void listen<IslandState>(STATE_EVENT, (s) => {
      this.state = s;
      for (const fn of this.listeners) fn(s);
    }).then(() => emitTo("panel", SYNC_EVENT, null));
  }

  get(): IslandState {
    return this.state;
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    fn(this.state);
    return () => this.listeners.delete(fn);
  }

  send(cmd: EngineCommand): void {
    void emitTo("panel", COMMAND_EVENT, cmd);
  }
}

function browserSource(): Source {
  const q = new URLSearchParams(location.search);
  const engine = q.get("engine");
  if (engine) {
    const token = q.get("token") ?? undefined;
    return new OwnerSource({ ws: async () => ({ url: engine, token }) });
  }
  return new OwnerSource({
    mock: { seek: q.get("seek") ?? undefined, speed: Number(q.get("speed") ?? "1") || 1, until: q.get("until") ?? undefined },
  });
}

interface AppBoot {
  mock_engine: boolean;
}

/** The panel window: owns the connection and re-broadcasts state for the other windows. */
export async function ownerSource(): Promise<Source> {
  if (!isTauri()) return browserSource();
  const boot = await invoke<AppBoot>("app_boot");
  const src = boot.mock_engine
    ? new OwnerSource({ mock: {} })
    : new OwnerSource({ ws: () => invoke<{ url: string; token?: string } | null>("engine_endpoint") });
  // Broadcast at most ~10 Hz; level events alone would be 20 Hz.
  let pending = false;
  src.subscribe(() => {
    if (pending) return;
    pending = true;
    setTimeout(() => {
      pending = false;
      void emitTo("settings", STATE_EVENT, src.get());
      void emitTo("setup", STATE_EVENT, src.get());
    }, 100);
  });
  void listen<EngineCommand>(COMMAND_EVENT, (cmd) => src.send(cmd));
  void listen(SYNC_EVENT, () => {
    void emitTo("settings", STATE_EVENT, src.get());
    void emitTo("setup", STATE_EVENT, src.get());
  });
  return src;
}

/** Settings and First-run windows. */
export function viewerSource(): Source {
  return isTauri() ? new RemoteSource() : browserSource();
}
