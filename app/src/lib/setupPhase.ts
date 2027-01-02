// What First-run's models step (and the island, if setup was skipped) says is happening: one line per phase,
// a row per model, the overall progress, and engine failures. Pure, so each state is unit-tested.

import type { IslandState, SetupItem } from "./store.ts";

export const MODEL_NAMES: Record<string, string> = {
  "model.e4b": "Gemma 4 E4B",
  "model.e2b": "Gemma 4 E2B",
  "model.tinyasr": "TinyASR",
  "model.silero": "Voice detection",
  "model.smart-turn": "Turn detection",
};
const MODEL_ROLES: Record<string, string> = {
  "model.e4b": "Planner",
  "model.e2b": "Planner",
  "model.tinyasr": "Speech recognition",
};

/** No hello for this long after start (or Retry): say so instead of waiting forever. */
export const HELLO_TIMEOUT_MS = 20_000;
/** Connected engine starting with no progress event for this long is reported as stalled with Retry. */
export const STALL_TIMEOUT_MS = 45_000;

/** All model files the real engine reports before it starts services (the planner model is chosen separately). */
export const REQUIRED_SPEECH_MODELS = ["model.tinyasr", "model.silero", "model.smart-turn"] as const;
export const PLANNER_MODELS = ["model.e4b", "model.e2b"] as const;

const OK = new Set(["ok", "granted", "ready", "done"]);
const SERVICE_OK = new Set(["ok", "restarted"]);
const FAILED = new Set(["failed", "error", "missing"]);
const FAILED_SERVICE = new Set(["failed", "error", "missing"]);
const DOWNLOADING = new Set(["downloading"]);
const CHECKING = new Set(["verifying", "checking", "starting", "loading"]);

/** The app's view of its engine process (src-tauri engine_health). */
export interface EngineHealth {
  state: "running" | "external" | "mock" | "missing" | "failed" | string;
  exits: number;
  last_error?: string | null;
  log_path?: string | null;
}

export interface ModelRow {
  item: string;
  name: string;
  role?: string;
  size?: string;
  state: "present" | "downloading" | "checking" | "failed" | "waiting";
  label: string;
  detail?: string;
}

export interface SetupView {
  /** One sentence: what is happening now. */
  line: string;
  /** 0..1 over all models, or null before the engine reports any. */
  progress: number | null;
  ready: boolean;
  failure?: { message: string; detail?: string };
  models: ModelRow[];
}

export function fmtBytes(b: number): string {
  if (b >= 1e9) return `${(b / 1e9).toFixed(1)} GB`;
  if (b >= 1e6) return `${Math.round(b / 1e6)} MB`;
  return `${Math.max(1, Math.round(b / 1e3))} KB`;
}

export function fmtEta(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  if (seconds < 60) return "less than a minute left";
  const min = Math.round(seconds / 60);
  if (min < 90) return `about ${min} min left`;
  return `about ${Math.round(min / 60)} h left`;
}

/** Bytes per second per item over a sliding window, from the byte counts in `setup` events. */
export class RateMeter {
  private samples = new Map<string, Array<{ t: number; b: number }>>();
  private readonly windowMs: number;
  constructor(windowMs = 8000) {
    this.windowMs = windowMs;
  }

  add(item: string, bytes: number, t: number): void {
    const list = this.samples.get(item) ?? [];
    if (list.length && bytes < list[list.length - 1].b) list.length = 0; // restarted download
    if (!list.length || list[list.length - 1].b !== bytes) list.push({ t, b: bytes });
    while (list.length > 2 && t - list[0].t > this.windowMs) list.shift();
    this.samples.set(item, list);
  }

  rate(item: string): number {
    const list = this.samples.get(item);
    if (!list || list.length < 2) return 0;
    const a = list[0];
    const z = list[list.length - 1];
    return z.t > a.t ? ((z.b - a.b) * 1000) / (z.t - a.t) : 0;
  }

  feed(setup: Record<string, SetupItem>, t: number): void {
    for (const it of Object.values(setup)) if (it.item.startsWith("model.") && it.bytes != null) this.add(it.item, it.bytes, t);
  }
}

function modelRow(m: SetupItem): ModelRow {
  const name = MODEL_NAMES[m.item] ?? m.item.slice(6);
  const size = m.total ? fmtBytes(m.total) : undefined;
  const base = { item: m.item, name, role: MODEL_ROLES[m.item], size };
  if (OK.has(m.status)) return { ...base, state: "present", label: "On this computer" };
  if (FAILED.has(m.status)) return { ...base, state: "failed", label: "Failed", detail: m.detail };
  if (DOWNLOADING.has(m.status)) {
    const p = m.progress ?? (m.bytes != null && m.total ? m.bytes / m.total : 0);
    return { ...base, state: "downloading", label: `${Math.round(p * 100)}%` };
  }
  if (CHECKING.has(m.status)) return { ...base, state: "checking", label: "Checking…" };
  return { ...base, state: "waiting", label: "Waiting" };
}

function overall(models: SetupItem[]): number | null {
  if (!models.length) return null;
  const withTotals = models.every((m) => m.total);
  if (withTotals) {
    const total = models.reduce((a, m) => a + (m.total ?? 0), 0);
    const done = models.reduce((a, m) => a + (OK.has(m.status) ? (m.total ?? 0) : Math.min(m.bytes ?? (m.progress ?? 0) * (m.total ?? 0), m.total ?? 0)), 0);
    return total ? done / total : null;
  }
  return models.reduce((a, m) => a + (OK.has(m.status) ? 1 : (m.progress ?? 0)), 0) / models.length;
}

export interface SetupInputs {
  health?: EngineHealth | null;
  /** Milliseconds since the engine was (re)started or the window opened. */
  waitedMs: number;
  /** Milliseconds since the last setup/state progress while connected. Defaults to waitedMs. */
  stalledMs?: number;
  rates?: RateMeter;
}

function serviceOk(it: SetupItem | undefined): boolean {
  return !!it && SERVICE_OK.has(it.status);
}

function isRemoteLlm(s: IslandState): boolean {
  const llm = s.setup.llm;
  return serviceOk(llm) && (llm?.detail ?? "").startsWith("remote ");
}

/** Every required model is present and verified; a partial model list or a lone model file is not ready. */
function modelsReady(s: IslandState): boolean {
  for (const key of REQUIRED_SPEECH_MODELS) {
    const m = s.setup[key];
    if (!m || !OK.has(m.status)) return false;
  }
  if (isRemoteLlm(s)) return true;
  return PLANNER_MODELS.some((key) => {
    const m = s.setup[key];
    return !!m && OK.has(m.status);
  });
}

export function setupView(s: IslandState, opt: SetupInputs): SetupView {
  const items = Object.values(s.setup);
  const order = Object.keys(MODEL_NAMES);
  const rank = (i: SetupItem) => (order.indexOf(i.item) + order.length + 1) % (order.length + 1);
  const models = items.filter((i) => i.item.startsWith("model.")).sort((a, b) => rank(a) - rank(b));
  const rows = models.map(modelRow);
  const progress = overall(models);
  const connected = s.conn === "open" || s.conn === "mock";
  const hasHello = !!s.engineVersion;
  const operationalPhase = s.phase !== "starting" && s.phase !== "error";
  const llm = s.setup.llm;
  const speech = s.setup.speech;
  const target = s.setup.target;
  const modelsOk = modelsReady(s);
  const llmOk = serviceOk(llm);
  const speechOk = serviceOk(speech);
  const targetOk = serviceOk(target);
  const ready = connected && hasHello && operationalPhase && modelsOk && llmOk && speechOk && targetOk;
  const h = opt.health;
  const view = (line: string, failure?: SetupView["failure"]): SetupView => ({ line, progress, ready: ready && !failure, failure, models: rows });

  // The app's own process watch beats waiting for a hello that will not come.
  if (h && (h.state === "failed" || h.state === "missing")) {
    const msg = h.state === "missing" ? "The engine is missing from this build." : `The engine stopped${h.last_error ? ":" : "."}`;
    return view(msg, { message: msg, detail: h.last_error ?? undefined });
  }
  if (s.conn === "incompatible") {
    const msg = "This engine needs a newer app.";
    return view(msg, { message: msg, detail: "Update Grounder Voice." });
  }
  if (!connected) {
    if (h && h.exits > 0) {
      const msg = `The engine stopped${h.last_error ? ":" : "."}`;
      return view(msg, { message: msg, detail: h.last_error ?? undefined });
    }
    if (hasHello && s.conn === "closed") {
      const msg = "The engine disconnected.";
      return view(msg, { message: msg, detail: s.connInfo || "It stopped responding. Click Retry to start it again." });
    }
    if (hasHello && opt.waitedMs >= HELLO_TIMEOUT_MS) {
      const msg = "The engine stopped responding.";
      return view(msg, { message: msg, detail: h?.last_error ?? s.connInfo ?? "Click Retry to start it again." });
    }
    if (!hasHello && opt.waitedMs >= HELLO_TIMEOUT_MS) {
      const msg = "The engine hasn’t answered in 20 seconds.";
      return view(msg, { message: msg, detail: h?.last_error ?? "Nothing in the log yet." });
    }
    return view(hasHello ? "Reconnecting to the engine…" : "Starting the engine…");
  }

  const failedModel = models.find((m) => FAILED.has(m.status));
  if (failedModel) {
    const name = MODEL_NAMES[failedModel.item] ?? failedModel.item.slice(6);
    const msg = `Couldn’t get ${name}.`;
    return view(msg, { message: msg, detail: failedModel.detail });
  }
  if (llm && FAILED_SERVICE.has(llm.status)) {
    const msg = "The model server didn’t start.";
    return view(msg, { message: msg, detail: llm.detail });
  }
  if (speech && FAILED_SERVICE.has(speech.status)) {
    const msg = "Speech didn’t start.";
    return view(msg, { message: msg, detail: speech.detail });
  }
  if (target && (FAILED_SERVICE.has(target.status) || target.status === "busy")) {
    const busy = target.status === "busy";
    const msg = busy ? "The computer is busy." : "Couldn’t connect to the computer.";
    return view(msg, { message: msg, detail: target.detail });
  }
  if (s.phase === "error") {
    const msg = "The engine couldn’t start.";
    return view(msg, { message: msg, detail: s.error?.message || s.detail || undefined });
  }

  let line = "Starting the engine…";
  const dl = models.filter((m) => DOWNLOADING.has(m.status));
  if (dl.length) {
    // Name the biggest download still running.
    const m = dl.reduce((a, b) => ((b.total ?? 0) - (b.bytes ?? 0) > (a.total ?? 0) - (a.bytes ?? 0) ? b : a));
    const name = MODEL_NAMES[m.item] ?? m.item.slice(6);
    if (m.bytes != null && m.total) {
      const rate = opt.rates?.rate(m.item) ?? 0;
      const eta = rate > 0 ? fmtEta((m.total - m.bytes) / rate) : "";
      line = `Downloading ${name} — ${fmtBytes(m.bytes)} of ${fmtBytes(m.total)}${eta ? `, ${eta}` : ""}`;
    } else {
      line = `Downloading ${name} — ${Math.round((m.progress ?? 0) * 100)}%`;
    }
  } else if (!modelsOk) {
    // Missing required models are still being checked; only files alone never make setup ready.
    line = "Checking models…";
  } else if (!llmOk) {
    line = "Loading the planner model…";
  } else if (!speechOk) {
    line = "Starting speech…";
  } else if (!targetOk) {
    line = "Connecting to the computer…";
  } else if (!operationalPhase) {
    line = "Starting the engine…";
  } else if (ready) {
    line = "Ready";
  } else {
    line = "Waiting for the engine…";
  }

  const stalledMs = opt.stalledMs ?? opt.waitedMs;
  if (!ready && stalledMs >= STALL_TIMEOUT_MS) {
    const msg = "The engine stopped making progress.";
    return view(msg, { message: msg, detail: h?.last_error ?? line });
  }
  return view(line);
}
