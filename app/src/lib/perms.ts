// Privacy permissions as the app process reads them (src-tauri/src/perms.rs), shown the same way in First-run
// and Settings: name, one-line reason, and either a check ("Allowed") or an action.

import { errorText } from "./errors.ts";
import { esc } from "./html.ts";
import { invoke } from "./tauri.ts";

export type PermState = "granted" | "denied" | "not_determined" | "restart";
export type PermKind = "microphone" | "accessibility" | "screen_recording";

export interface PermStatus {
  os: "macos" | "windows" | "other";
  microphone: PermState | null;
  accessibility: PermState | null;
  screen_recording: PermState | null;
}

export interface PermRow {
  kind: PermKind;
  name: string;
  why: string;
  /** ok: a check; allow: an Allow button; restart: granted, the app must relaunch to use it. */
  view: "ok" | "allow" | "restart";
  /** Shown under the reason: what the user still has to do. */
  note?: string;
  /** Offer Reset next to Allow: the switch may be on for an older build that macOS no longer matches. */
  reset?: boolean;
}

/** Where the switch lives in System Settings, for the "Not working" note. */
const PANE: Partial<Record<PermKind, string>> = {
  accessibility: "Accessibility",
  screen_recording: "Screen & System Audio Recording",
};

const META: Record<PermKind, { name: string; why: string }> = {
  microphone: { name: "Microphone", why: "To hear you." },
  accessibility: { name: "Accessibility", why: "To click and type for you." },
  screen_recording: { name: "Screen Recording", why: "To read what is on screen." },
};

/** One row per permission that applies on this OS, in a fixed order. */
export function permRows(st: PermStatus): PermRow[] {
  const rows: PermRow[] = [];
  for (const kind of ["microphone", "accessibility", "screen_recording"] as const) {
    const v = st[kind];
    if (v == null) continue; // not on this OS
    const m = META[kind];
    const why = kind === "microphone" && st.os === "windows" ? "To hear you. Desktop apps must be allowed too." : m.why;
    if (v === "granted") rows.push({ kind, ...m, why, view: "ok" });
    else if (v === "restart") rows.push({ kind, ...m, why, view: "restart", note: "Restart Grounder Voice to finish." });
    else if (v === "denied" && st.os === "macos" && PANE[kind])
      // Asked before and still not trusted. On macOS this is also what a stale switch looks like: unsigned builds
      // are keyed by code hash, so after an update the switch can be on while the app is not trusted.
      rows.push({
        kind,
        ...m,
        why,
        view: "allow",
        reset: true,
        note: `Not working — turn Grounder Voice off and on again in ${PANE[kind]}, or click Reset.`,
      });
    else
      rows.push({
        kind,
        ...m,
        why,
        view: "allow",
        note: v === "denied" ? `Turned off in ${st.os === "macos" ? "System Settings" : "Settings"}.` : undefined,
      });
  }
  return rows;
}

export function missingCount(st: PermStatus): number {
  return permRows(st).filter((r) => r.view !== "ok").length;
}

export type PermErrorKey = PermKind | "general";
export type PermErrors = Partial<Record<PermErrorKey, string>>;

/** Drop a row's error once polling shows the permission is resolved (allowed or waiting for relaunch). */
export function permErrorsAfterStatus(errors: PermErrors, rows: PermRow[]): PermErrors {
  const next: PermErrors = { ...errors };
  for (const kind of ["microphone", "accessibility", "screen_recording"] as const) {
    if (!next[kind]) continue;
    const row = rows.find((r) => r.kind === kind);
    if (!row || row.view === "ok" || row.view === "restart") delete next[kind];
  }
  return next;
}

export function permErrorText(e: unknown): string {
  return errorText(e);
}

export function permRowsHtml(rows: PermRow[], errors: PermErrors = {}): string {
  const rowHtml = rows
    .map((r) => {
      const right =
        r.view === "ok"
          ? `<span class="status ok"><span class="check" aria-hidden="true"></span>Allowed</span>`
          : r.view === "restart"
            ? `<button type="button" data-relaunch>Restart</button>`
            : `<span class="acts">${r.reset ? `<button type="button" data-reset="${r.kind}">Reset</button>` : ""}<button type="button" data-allow="${r.kind}">Allow</button></span>`;
      const note = r.note ? ` <span class="${r.view === "restart" ? "todo" : "off"}">${esc(r.note)}</span>` : "";
      const err = errors[r.kind]
        ? `<div class="row perm-error" data-perm-error="${r.kind}" role="alert"><span class="msg">${esc(errors[r.kind])}</span></div>`
        : "";
      return `<div class="row perm" data-perm="${r.kind}" data-view="${r.view}"><div class="name">${esc(r.name)}<small>${esc(r.why)}${note}</small></div>${right}</div>${err}`;
    })
    .join("");
  const general = errors.general
    ? `<div class="row perm-error" data-perm-error="general" role="alert"><span class="msg">${esc(errors.general)}</span></div>`
    : "";
  return rowHtml + general;
}

export type PermAction = PermKind | "relaunch";

export function permErrorKey(action: PermAction): PermErrorKey {
  return action === "relaunch" ? "general" : action;
}

export interface PermHandlers {
  after?: () => void;
  onAction?: (action: PermAction) => void;
  onError?: (action: PermAction, message: string) => void;
}

/** Wire a container's Allow / Reset / Restart buttons. Native failures go to onError, never swallowed. */
export function wirePermButtons(el: HTMLElement, handlers: PermHandlers | (() => void)): void {
  const h: PermHandlers = typeof handlers === "function" ? { after: handlers } : handlers;
  el.addEventListener("click", async (e) => {
    const b = (e.target as HTMLElement).closest("button");
    if (!b) return;
    let action: PermAction;
    let run: () => Promise<unknown>;
    if (b.dataset.allow) {
      const kind = b.dataset.allow as PermKind;
      action = kind;
      run = () => invoke("request_permission", { kind });
    } else if (b.dataset.reset) {
      const kind = b.dataset.reset as PermKind;
      action = kind;
      run = () => invoke("reset_permission", { kind });
    } else if ("relaunch" in b.dataset) {
      action = "relaunch";
      run = () => invoke("relaunch_app");
    } else return;
    b.disabled = true;
    try {
      await run();
      h.onAction?.(action);
    } catch (err) {
      h.onError?.(action, permErrorText(err));
    } finally {
      b.disabled = false;
      h.after?.();
    }
  });
}

/**
 * Read the status every second while the window is visible, so a row flips to the check as soon as the user
 * switches it on in System Settings. Returns a stop function.
 */
export function pollPerms(fn: (st: PermStatus) => void, ms = 1000): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const tick = async () => {
    if (stopped) return;
    if (document.visibilityState === "visible") {
      const st = await invoke<PermStatus>("permission_status").catch(() => null);
      if (st && !stopped) fn(st);
    }
    timer = setTimeout(tick, ms);
  };
  void tick();
  return () => {
    stopped = true;
    clearTimeout(timer);
  };
}
