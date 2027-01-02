// Thin wrappers so the same pages run inside Tauri and in a plain browser (dev server, Playwright).

import { invoke as tauriInvoke } from "@tauri-apps/api/core";
import { emitTo as tauriEmitTo, listen as tauriListen } from "@tauri-apps/api/event";

export function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  if (!isTauri()) return browserInvoke<T>(cmd, args);
  return tauriInvoke<T>(cmd, args);
}

export async function listen<T>(event: string, fn: (payload: T) => void): Promise<() => void> {
  if (!isTauri()) return () => {};
  return tauriListen<T>(event, (e) => fn(e.payload));
}

export async function emitTo(target: string, event: string, payload: unknown): Promise<void> {
  if (!isTauri()) return;
  await tauriEmitTo(target, event, payload);
}

// ---- browser stand-ins for the Rust commands ----

export interface AppSettings {
  hotkey: string;
  /** Press to toggle listening, or hold to talk. */
  hotkey_mode: "toggle" | "hold";
  launch_at_login: boolean;
  first_run_done: boolean;
  developer: boolean;
  /** Read-only here: only request_permission changes it. */
  permissions_requested?: string[];
  /** Read-only here: only the confirm_local_target command changes it. */
  local_confirmed?: boolean;
}

export const DEFAULT_HOTKEY = /Win/i.test(typeof navigator !== "undefined" ? navigator.userAgent : "")
  ? "Ctrl+Alt+Space"
  : "Alt+Space";

function loadBrowserSettings(): AppSettings {
  const base: AppSettings = {
    hotkey: DEFAULT_HOTKEY,
    hotkey_mode: "toggle",
    launch_at_login: false,
    first_run_done: false,
    developer: false,
  };
  try {
    const raw = localStorage.getItem("app-settings");
    if (raw) return { ...base, ...JSON.parse(raw) };
  } catch {
    /* private mode */
  }
  return base;
}

async function browserInvoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  // Recorded for the browser tests (e2e/run.mjs), which check what the panel asks the native shell to do.
  const w = window as unknown as { __invokes?: Array<{ cmd: string; args?: Record<string, unknown> }> };
  (w.__invokes ??= []).push({ cmd, args });
  switch (cmd) {
    case "get_app_settings":
      return loadBrowserSettings() as T;
    case "set_app_settings": {
      const next = { ...loadBrowserSettings(), ...(args?.settings as Partial<AppSettings>) };
      try {
        localStorage.setItem("app-settings", JSON.stringify(next));
      } catch {
        /* ignore */
      }
      return next as T;
    }
    case "app_boot": {
      // ?dev=win-vm previews a developer build (VM target by default, "This computer" needs a confirmation).
      const dev = new URLSearchParams(location.search).get("dev");
      return { mock_engine: true, engine: { kind: "mock" }, dev_target: dev, local_confirmed: false, log_dir: null } as T;
    }
    case "permission_status": {
      // ?perms=granted,denied,restart previews microphone, accessibility, screen recording (macOS).
      const q = new URLSearchParams(location.search);
      const win = q.get("os") === "windows";
      const [m, a, r] = (q.get("perms") ?? "granted,denied,not_determined").split(",");
      return (win
        ? { os: "windows", microphone: m, accessibility: null, screen_recording: null }
        : { os: "macos", microphone: m, accessibility: a, screen_recording: r }) as T;
    }
    case "engine_health": {
      // ?health=failed&err=... previews an engine that crashed on start.
      const q = new URLSearchParams(location.search);
      const h = q.get("health");
      if (!h) return { state: "mock", exits: 0, last_error: null, log_path: null } as T;
      return { state: h, exits: h === "failed" ? 3 : 0, last_error: q.get("err"), log_path: "~/Library/Application Support/GrounderVoice/logs/engine.log" } as T;
    }
    case "system_info":
      return { os: /Win/i.test(navigator.userAgent) ? "windows" : "macos", total_ram_gb: 16, arch: "aarch64" } as T;
    default:
      return undefined as T;
  }
}
