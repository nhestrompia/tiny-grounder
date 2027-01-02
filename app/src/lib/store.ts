// Island state: a pure reducer over engine events plus a few UI timers. No DOM here, so it unit-tests in Node.

import type { EngineEvent, Phase, StepStatus } from "./protocol.ts";
import type { ConnState } from "./client.ts";

export interface StepView {
  id: string;
  label: string;
  status: StepStatus;
  evidence?: string;
}

export interface SetupItem {
  item: string;
  status: string;
  progress?: number;
  detail?: string;
  guide?: string;
  /** Download progress in bytes, when the engine reports it. */
  bytes?: number;
  total?: number;
}

export interface IslandState {
  conn: ConnState | "mock";
  connInfo?: string;
  engineVersion?: string;
  phase: Phase;
  detail?: string;
  /** Live words while the user speaks. Cleared when the turn is final. */
  partial: string;
  /** Last final user turn. */
  turn: string;
  steps: StepView[];
  currentStepId?: string;
  ask?: { id: string; question: string; options: string[] };
  result?: { summary: string; verified: boolean; answer?: string; outcome?: string; at: number };
  error?: { code: string; message: string; at: number };
  /** Last ~48 rms samples, newest last. */
  levels: number[];
  setup: Record<string, SetupItem>;
  engineSettings: Record<string, unknown>;
  /** Allowed values per engine setting (from the `settings` reply), e.g. `mic_device`. */
  engineOptions: Record<string, unknown[]>;
  /** The planner model the engine runs ("e4b" / "e2b"), once known. */
  model?: string;
}

export const LEVEL_SAMPLES = 48;
export const RESULT_MS = 3000;
export const ERROR_MS = 6000;

export function initialState(): IslandState {
  return {
    conn: "connecting",
    phase: "starting",
    partial: "",
    turn: "",
    steps: [],
    levels: new Array(LEVEL_SAMPLES).fill(0),
    setup: {},
    engineSettings: {},
    engineOptions: {},
  };
}

export function reduce(s: IslandState, ev: EngineEvent, now: number): IslandState {
  switch (ev.type) {
    case "hello":
      return {
        ...s,
        engineVersion: ev.engine_version,
        engineSettings: ev.settings ? { ...s.engineSettings, ...ev.settings } : s.engineSettings,
        model: ev.model ?? s.model,
      };
    case "state": {
      const next: IslandState = { ...s, phase: ev.phase, detail: ev.detail };
      if (ev.phase !== "asking") next.ask = undefined;
      if (ev.phase === "hearing") {
        // A new utterance starts: the old result card goes away.
        next.result = undefined;
        next.error = undefined;
      }
      if (ev.phase !== "listening" && ev.phase !== "hearing") {
        // Quiet the waveform when the mic is not the focus.
        next.levels = s.levels.map(() => 0);
      }
      return next;
    }
    case "partial":
      return { ...s, partial: ev.text, result: undefined, error: undefined };
    case "turn":
      return { ...s, partial: "", turn: ev.text, steps: [], currentStepId: undefined, result: undefined, error: undefined };
    case "plan":
      return {
        ...s,
        steps: ev.steps.map((p) => ({ id: p.id, label: p.label, status: p.status ?? ("pending" as StepStatus) })),
        currentStepId: undefined,
      };
    case "step": {
      let found = false;
      const steps = s.steps.map((st) => {
        if (st.id !== ev.id) return st;
        found = true;
        return { ...st, status: ev.status, label: ev.label ?? st.label, evidence: ev.evidence ?? st.evidence };
      });
      if (!found) steps.push({ id: ev.id, label: ev.label ?? ev.id, status: ev.status, evidence: ev.evidence });
      return { ...s, steps, currentStepId: ev.status === "running" ? ev.id : s.currentStepId === ev.id ? undefined : s.currentStepId };
    }
    case "ask":
      return { ...s, ask: { id: ev.id, question: ev.question, options: ev.options } };
    case "done":
      return {
        ...s,
        ask: undefined,
        currentStepId: undefined,
        result: { summary: ev.summary, verified: ev.verified, answer: ev.answer, outcome: ev.outcome, at: now },
        error: undefined,
      };
    case "error":
      return { ...s, error: { code: ev.code, message: ev.message, at: now }, ask: undefined };
    case "level": {
      const levels = s.levels.slice(1);
      levels.push(ev.rms);
      return { ...s, levels };
    }
    case "setup":
      return {
        ...s,
        setup: {
          ...s.setup,
          [ev.item]: { item: ev.item, status: ev.status, progress: ev.progress, detail: ev.detail, guide: ev.guide, bytes: ev.bytes, total: ev.total },
        },
      };
    case "settings":
      return {
        ...s,
        engineSettings: { ...s.engineSettings, ...ev.values },
        engineOptions: ev.options && Object.keys(ev.options).length ? { ...s.engineOptions, ...ev.options } : s.engineOptions,
      };
  }
}

/** The one line the island shows for a finished request: the concise action summary, never the raw answer. */
export function resultText(r: NonNullable<IslandState["result"]>): string {
  const summary = r.summary.trim();
  if (summary) return summary;
  return r.verified ? "Verified." : "Unverified.";
}

/** Drop result/error cards whose time is up. Returns the same object when nothing changes. */
export function expire(s: IslandState, now: number): IslandState {
  let next = s;
  if (s.result && now - s.result.at >= RESULT_MS) next = { ...next, result: undefined, steps: [], turn: "" };
  if (s.error && now - s.error.at >= ERROR_MS) next = { ...next, error: undefined };
  return next;
}

/**
 * What the island shows. `idle`: nothing (on a notched Mac it is exactly the notch). `listen`: widened beside the
 * notch, waveform and mic dot. `card`: dropped into a compact card (live words, the current step, a question,
 * the result, an error).
 */
export type IslandMode = "idle" | "listen" | "card";

export function islandMode(s: IslandState): IslandMode {
  if (s.error || s.result || s.ask) return "card";
  if (s.phase === "thinking" || s.phase === "acting" || s.phase === "asking" || s.phase === "speaking") return "card";
  if (s.partial) return "card";
  if (s.phase === "listening" || s.phase === "hearing") return "listen";
  return "idle";
}

/** The task is active: Esc Esc and Stop apply. */
export function isBusy(s: IslandState): boolean {
  return s.phase === "thinking" || s.phase === "acting" || s.phase === "asking" || s.phase === "speaking";
}

export function isListening(s: IslandState): boolean {
  return s.phase !== "idle" && s.phase !== "starting" && s.phase !== "error";
}

export function phaseLabel(s: IslandState): string {
  if (s.conn === "closed") return "Engine offline";
  if (s.conn === "incompatible") return "Update needed";
  switch (s.phase) {
    case "starting":
      return "Starting";
    case "idle":
      return "Ready";
    case "listening":
      return "Listening";
    case "hearing":
      return "Hearing you";
    case "thinking":
      return "Thinking";
    case "acting":
      return "Working";
    case "asking":
      return "Needs you";
    case "speaking":
      return "Speaking";
    case "error":
      return "Problem";
  }
}
