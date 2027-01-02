// Protocol v1 between the app and `grounder-voice serve`.
// Source of truth: docs/voice-engine-protocol.md (t3/voice-engine). Every frame is one JSON object with a `type`
// field; unknown fields are ignored, unknown types are dropped.

export const PROTOCOL_VERSION = 1;

export const PHASES = [
  "starting",
  "idle",
  "listening",
  "hearing",
  "thinking",
  "acting",
  "asking",
  "speaking",
  "error",
] as const;
export type Phase = (typeof PHASES)[number];

export type StepStatus = "pending" | "running" | "done" | "failed" | "skipped";
const STEP_STATUSES: readonly StepStatus[] = ["pending", "running", "done", "failed", "skipped"];
const OUTCOMES: readonly string[] = ["done-verified", "done-unverified", "blocked", "stopped", "error"];

export interface PlanStep {
  id: string;
  label: string;
  status?: StepStatus;
}

export type Outcome = "done-verified" | "done-unverified" | "blocked" | "stopped" | "error";

export type EngineEvent =
  | { type: "hello"; protocol: number; engine_version: string; settings?: Record<string, unknown>; model?: string | null }
  | { type: "state"; phase: Phase; detail?: string }
  | { type: "partial"; text: string }
  | { type: "turn"; text: string }
  | { type: "plan"; steps: PlanStep[] }
  | { type: "step"; id: string; status: StepStatus; label?: string; evidence?: string }
  | { type: "ask"; id: string; question: string; options: string[] }
  | { type: "done"; summary: string; verified: boolean; answer?: string; outcome?: Outcome }
  | { type: "error"; code: string; message: string }
  | { type: "level"; rms: number }
  | { type: "setup"; item: string; status: string; progress?: number; detail?: string; guide?: string; bytes?: number; total?: number }
  // Reply to every settings{get|set}: current values and the allowed options per key.
  | { type: "settings"; values: Record<string, unknown>; options?: Record<string, unknown[]> };

export type EngineCommand =
  | { type: "listen"; on: boolean }
  | { type: "ptt"; down: boolean }
  | { type: "text"; request: string }
  | { type: "answer"; id: string; option?: string; text?: string }
  | { type: "stop" }
  | { type: "undo" }
  | { type: "settings"; get?: string[] | true; set?: Record<string, unknown> }
  | { type: "shutdown" };

const isStr = (v: unknown): v is string => typeof v === "string";
const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const isObj = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** Parse one frame. Returns null for anything malformed or unknown, so a newer engine cannot crash the UI. */
export function parseEvent(raw: string): EngineEvent | null {
  let v: unknown;
  try {
    v = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isObj(v) || !isStr(v.type)) return null;
  switch (v.type) {
    case "hello":
      return isNum(v.protocol)
        ? {
            type: "hello",
            protocol: v.protocol,
            engine_version: isStr(v.engine_version) ? v.engine_version : "?",
            settings: isObj(v.settings) ? v.settings : undefined,
            model: isStr(v.model) ? v.model : null,
          }
        : null;
    case "state":
      return isStr(v.phase) && (PHASES as readonly string[]).includes(v.phase)
        ? { type: "state", phase: v.phase as Phase, detail: isStr(v.detail) ? v.detail : undefined }
        : null;
    case "partial":
    case "turn":
      return isStr(v.text) ? { type: v.type, text: v.text } : null;
    case "plan": {
      if (!Array.isArray(v.steps)) return null;
      const steps: PlanStep[] = [];
      for (const s of v.steps) {
        if (!isObj(s) || !(isStr(s.id) || isNum(s.id)) || !isStr(s.label)) return null;
        const st = isStr(s.status) && STEP_STATUSES.includes(s.status as StepStatus) ? (s.status as StepStatus) : undefined;
        steps.push(st ? { id: String(s.id), label: s.label, status: st } : { id: String(s.id), label: s.label });
      }
      return { type: "plan", steps };
    }
    case "step":
      if (!(isStr(v.id) || isNum(v.id)) || !isStr(v.status)) return null;
      return {
        type: "step",
        id: String(v.id),
        status: v.status as StepStatus,
        label: isStr(v.label) ? v.label : undefined,
        evidence: isStr(v.evidence) ? v.evidence : undefined,
      };
    case "ask":
      if (!(isStr(v.id) || isNum(v.id)) || !isStr(v.question)) return null;
      return {
        type: "ask",
        id: String(v.id),
        question: v.question,
        options: Array.isArray(v.options) ? v.options.filter(isStr) : [],
      };
    case "done":
      return isStr(v.summary)
        ? {
            type: "done",
            summary: v.summary,
            verified: v.verified === true,
            answer: isStr(v.answer) && v.answer !== "" ? v.answer : undefined,
            outcome: isStr(v.outcome) && OUTCOMES.includes(v.outcome) ? (v.outcome as Outcome) : undefined,
          }
        : null;
    case "error":
      return { type: "error", code: isStr(v.code) ? v.code : "unknown", message: isStr(v.message) ? v.message : "" };
    case "level":
      return isNum(v.rms) ? { type: "level", rms: Math.max(0, Math.min(1, v.rms)) } : null;
    case "setup":
      if (!isStr(v.item) || !isStr(v.status)) return null;
      return {
        type: "setup",
        item: v.item,
        status: v.status,
        progress: isNum(v.progress) ? Math.max(0, Math.min(1, v.progress)) : undefined,
        detail: isStr(v.detail) ? v.detail : undefined,
        guide: isStr(v.guide) ? v.guide : undefined,
        bytes: isNum(v.bytes) && v.bytes >= 0 ? v.bytes : undefined,
        total: isNum(v.total) && v.total > 0 ? v.total : undefined,
      };
    case "settings":
    {
      const options: Record<string, unknown[]> = {};
      if (isObj(v.options)) for (const [k, o] of Object.entries(v.options)) if (Array.isArray(o)) options[k] = o;
      return { type: "settings", values: isObj(v.values) ? v.values : {}, options };
    }
    default:
      return null;
  }
}

export function encodeCommand(cmd: EngineCommand): string {
  return JSON.stringify(cmd);
}
