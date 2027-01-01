// First-run: one step per screen. 1) permissions, 2) the model download, 3) try the shortcut.

import { viewerSource } from "../lib/source.ts";
import type { IslandState, SetupItem } from "../lib/store.ts";
import { accelCaps } from "../lib/accel.ts";
import { invoke, isTauri } from "../lib/tauri.ts";
import type { AppSettings } from "../lib/tauri.ts";
import { esc } from "../lib/html.ts";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

interface SystemInfo {
  os: "macos" | "windows" | "linux";
  total_ram_gb: number;
}

interface Perm {
  item: string;
  name: string;
  why: string;
  pane: string;
  os: Array<SystemInfo["os"]>;
}

// Item names and statuses: docs/voice-engine-protocol.md → "setup items and statuses".
const PERMS: Perm[] = [
  { item: "permission.microphone", name: "Microphone", why: "To hear you.", pane: "microphone", os: ["macos"] },
  { item: "permission.windows_microphone", name: "Microphone", why: "To hear you. Also allow desktop apps.", pane: "microphone", os: ["windows"] },
  { item: "permission.accessibility", name: "Accessibility", why: "To click and type for you.", pane: "accessibility", os: ["macos"] },
  { item: "permission.screen_recording", name: "Screen Recording", why: "To read what is on screen.", pane: "screen_recording", os: ["macos"] },
];

const MODEL_NAMES: Record<string, string> = {
  "model.e4b": "Planner (Gemma 4 E4B)",
  "model.e2b": "Planner (Gemma 4 E2B)",
  "model.tinyasr": "Speech recognition",
  "model.silero": "Voice detection",
  "model.smart-turn": "Turn detection",
};

const OTHER_NAMES: Record<string, string> = {
  ram: "Memory",
  llm: "Model server",
  speech: "Speech engine",
  target: "Computer connection",
};

const STEPS = ["perms", "models", "shortcut"] as const;
type Step = (typeof STEPS)[number];

const OK = new Set(["ok", "granted", "ready", "done"]);
const BAD = new Set(["missing", "denied", "restricted", "error", "failed"]);
const BUSY = new Set(["downloading", "verifying", "loading", "starting", "connecting", "restarted"]);

function statusHtml(it: SetupItem | undefined, kind: "perm" | "model"): string {
  if (!it) return `<span class="status">Checking…</span>`;
  if (OK.has(it.status)) return `<span class="status ok">${kind === "perm" ? "Allowed" : "Ready"}</span>`;
  if (it.status === "not_determined") return `<span class="status">Not asked yet</span>`;
  if (it.status === "warning") return `<span class="status attention">${esc(it.detail ?? "Warning")}</span>`;
  if (BUSY.has(it.status) && it.progress != null) return `<span class="status">${Math.round(it.progress * 100)}%</span>`;
  if (BUSY.has(it.status))
    return `<span class="status">${esc(it.status === "verifying" ? "Checking…" : it.status === "connecting" ? "Connecting…" : it.status === "restarted" ? "Restarted" : "Starting…")}</span>`;
  if (BAD.has(it.status)) return `<span class="status bad">${kind === "perm" ? "Not allowed" : "Failed"}</span>`;
  return `<span class="status">${esc(it.status)}</span>`;
}

/** Overall download progress: finished models count as 1, the rest by their own progress. */
function totalProgress(models: SetupItem[]): number | null {
  if (!models.length) return null;
  const sum = models.reduce((a, m) => a + (OK.has(m.status) ? 1 : (m.progress ?? 0)), 0);
  return sum / models.length;
}

async function main(): Promise<void> {
  const q = new URLSearchParams(location.search);
  const sys = await invoke<SystemInfo>("system_info");
  const os = (!isTauri() && (q.get("os") as SystemInfo["os"])) || sys.os;
  const mac = os === "macos";
  const ram = (!isTauri() && Number(q.get("ram"))) || sys.total_ram_gb;
  let app = await invoke<AppSettings>("get_app_settings");
  const perms = PERMS.filter((p) => p.os.includes(os));
  let step: Step = (!isTauri() && (STEPS as readonly string[]).includes(q.get("step") ?? "") ? q.get("step") : "perms") as Step;
  let heard = "";
  let sawListening = false;

  if (ram && ram < 16) {
    const el = $("ram");
    el.hidden = false;
    el.innerHTML = `<strong>This computer has ${esc(Math.round(ram))} GB of memory.</strong>Grounder Voice is built for 16 GB or more. It will run, but replies will be slower.`;
  }
  $("perms-lead").textContent = mac
    ? "Three permissions, asked once. Everything runs on this computer; nothing you say leaves it."
    : "Everything runs on this computer; nothing you say leaves it.";

  const src = viewerSource();

  function renderPerms(s: IslandState): number {
    let left = 0;
    $("perms").innerHTML = perms
      .map((p) => {
        const it = s.setup[p.item];
        const needs = !it || !OK.has(it.status);
        if (needs) left++;
        // The button opens the exact pane, so the row needs no path; a denied permission says so in its line.
        const right = needs
          ? `<button type="button" data-pane="${esc(p.pane)}">${mac ? "Open Settings" : "Open"}</button>`
          : statusHtml(it, "perm");
        const why = it && BAD.has(it.status) ? `${p.why} <span class="off">Turned off in ${mac ? "System Settings" : "Settings"}.</span>` : esc(p.why);
        return `<div class="row"><div class="name">${esc(p.name)}<small>${why}</small></div>${right}</div>`;
      })
      .join("");
    return left;
  }

  function renderModels(s: IslandState): void {
    const items = Object.values(s.setup);
    const models = items.filter((i) => i.item.startsWith("model."));
    // Other checks only appear when they need attention.
    const other = items.filter(
      (i) => !i.item.startsWith("model.") && !i.item.startsWith("permission.") && (BAD.has(i.status) || i.status === "warning"),
    );
    if (models.length || other.length)
      $("models").innerHTML = [
        ...models.map(
          (m) =>
            `<div class="row"><div class="name">${esc(MODEL_NAMES[m.item] ?? m.item.slice(6))}${m.status === "failed" && m.detail ? `<small>${esc(m.detail)}</small>` : ""}</div>${statusHtml(m, "model")}</div>`,
        ),
        ...other.map(
          (o) =>
            `<div class="row"><div class="name">${esc(OTHER_NAMES[o.item] ?? o.item)}${o.detail && o.status !== "warning" ? `<small>${esc(o.detail)}</small>` : ""}</div>${statusHtml(o, "model")}</div>`,
        ),
      ].join("");
    const p = totalProgress(models);
    const bar = $("total-bar");
    (bar.firstElementChild as HTMLElement).style.transform = `scaleX(${(p ?? 0).toFixed(3)})`;
    bar.setAttribute("aria-valuenow", String(Math.round((p ?? 0) * 100)));
    $("total-pct").textContent = p == null ? "" : `${Math.round(p * 100)}%`;
    const done = p === 1;
    $("models-title").textContent = done ? "Models ready" : "Getting the models";
    $("models-lead").textContent = done
      ? "Everything is on this computer."
      : s.conn === "closed"
        ? "The engine is not running yet."
        : "A one-time download. You can keep using your computer.";
  }

  function renderShortcut(s: IslandState): void {
    const hero = $("hero");
    hero.replaceChildren(...accelCaps(app.hotkey, mac).map((k) => Object.assign(document.createElement("kbd"), { textContent: k })));
    $("shortcut-lead").textContent =
      app.hotkey_mode === "hold" ? "Hold the shortcut while you talk, then let go." : "Press the shortcut, then say what you want done.";
    if (s.phase === "listening" || s.phase === "hearing") sawListening = true;
    if (sawListening && s.turn) heard = s.turn;
    const tried = $("tried");
    tried.classList.toggle("ok", !!heard);
    tried.textContent = heard ? `Heard: “${heard}”` : sawListening ? "Listening…" : "";
  }

  function render(): void {
    const s = src.get();
    const i = STEPS.indexOf(step);
    for (const sec of document.querySelectorAll<HTMLElement>(".step")) sec.hidden = sec.dataset.step !== step;
    document.querySelectorAll("#dots i").forEach((d, j) => d.classList.toggle("on", j === i));
    const left = renderPerms(s);
    renderModels(s);
    renderShortcut(s);
    $("back").hidden = i === 0;
    $("later").hidden = i === STEPS.length - 1;
    const next = $("next");
    if (step === "perms") next.textContent = left ? "Continue anyway" : "Continue";
    else if (step === "models") next.textContent = "Continue";
    else next.textContent = "Done";

  }

  src.subscribe(render);
  render();

  $("perms").addEventListener("click", (e) => {
    const b = (e.target as HTMLElement).closest("button");
    if (b?.dataset.pane) void invoke("open_privacy_pane", { pane: b.dataset.pane });
  });
  const go = (d: number) => {
    const i = Math.min(Math.max(STEPS.indexOf(step) + d, 0), STEPS.length - 1);
    step = STEPS[i];
    render();
    ($("next") as HTMLButtonElement).focus();
  };
  const finish = async (done: boolean) => {
    if (done) {
      const cur = await invoke<AppSettings>("get_app_settings");
      await invoke("set_app_settings", { settings: { ...cur, first_run_done: true } });
    }
    await invoke("close_window", { label: "setup" });
  };
  $("next").addEventListener("click", () => (step === "shortcut" ? void finish(true) : go(1)));
  $("back").addEventListener("click", () => go(-1));
  $("later").addEventListener("click", () => void finish(false));
  $("change").addEventListener("click", () => void invoke("open_window", { label: "settings" }));
  window.addEventListener("focus", async () => {
    // The shortcut may have changed in Settings.
    app = await invoke<AppSettings>("get_app_settings");
    render();
  });
}

void main();
