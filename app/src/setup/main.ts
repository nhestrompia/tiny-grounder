import { viewerSource } from "../lib/source.ts";
import type { SetupItem } from "../lib/store.ts";
import { invoke, isTauri } from "../lib/tauri.ts";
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
  "model.e4b": "Planner model (Gemma 4 E4B)",
  "model.e2b": "Planner model (Gemma 4 E2B)",
  "model.tinyasr": "Speech recognition (TinyASR)",
  "model.silero": "Voice detection",
  "model.smart-turn": "Turn detection",
};

const OTHER_NAMES: Record<string, string> = {
  ram: "Memory",
  llm: "Model server",
  speech: "Speech engine",
  target: "Computer connection",
};

const OK = new Set(["ok", "granted", "ready", "done"]);
const BAD = new Set(["missing", "denied", "restricted", "error", "failed"]);
const BUSY = new Set(["downloading", "verifying", "loading", "starting", "connecting", "restarted"]);

function statusHtml(it: SetupItem | undefined, kind: "perm" | "model"): string {
  if (!it) return `<span class="status">Checking…</span>`;
  if (OK.has(it.status)) return `<span class="status ok">${kind === "perm" ? "Allowed" : "Ready"}</span>`;
  if (it.status === "not_determined") return `<span class="status">Not asked yet</span>`;
  if (it.status === "warning") return `<span class="status attention">${esc(it.detail ?? "Warning")}</span>`;
  if (BUSY.has(it.status) && it.progress == null)
    return `<span class="status busy">${esc(it.status === "verifying" ? "Checking…" : it.status === "connecting" ? "Connecting…" : it.status === "restarted" ? "Restarted" : "Starting…")}</span>`;
  if (BUSY.has(it.status)) {
    const p = it.progress ?? 0;
    return `<div class="progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(p * 100)}"><i style="transform:scaleX(${p.toFixed(3)})"></i></div>
      <span class="status busy">${Math.round(p * 100)}%</span>`;
  }
  if (BAD.has(it.status)) return `<span class="status bad">${kind === "perm" ? "Not allowed" : "Failed"}</span>`;
  return `<span class="status">${esc(it.status)}</span>`;
}

async function main(): Promise<void> {
  const q = new URLSearchParams(location.search);
  const sys = await invoke<SystemInfo>("system_info");
  const os = (!isTauri() && (q.get("os") as SystemInfo["os"])) || sys.os;
  const ram = (!isTauri() && Number(q.get("ram"))) || sys.total_ram_gb;
  if (ram && ram < 16) {
    const el = $("ram");
    el.hidden = false;
    el.innerHTML = `<strong>This computer has ${esc(Math.round(ram))} GB of memory.</strong> Grounder Voice is built for 16 GB or more.
      It will run, but replies will be slower and other apps may feel sluggish.`;
  }
  const perms = PERMS.filter((p) => p.os.includes(os));
  const src = viewerSource();
  src.subscribe((s) => {
    $("perms").innerHTML = perms
      .map((p) => {
        const it = s.setup[p.item];
        const needs = !it || !OK.has(it.status);
        const btn = needs
          ? `<button data-pane="${esc(p.pane)}">${os === "macos" ? "Open System Settings" : "Open privacy settings"}</button>`
          : "";
        const why = needs && it?.guide ? `${p.why} ${it.guide}` : p.why;
        return `<div class="row"><div class="name">${esc(p.name)}<small>${esc(why)}</small></div>${statusHtml(it, "perm")}${btn}</div>`;
      })
      .join("");
    const items = Object.values(s.setup);
    const models = items.filter((i) => i.item.startsWith("model."));
    if (models.length)
      $("models").innerHTML = models
        .map(
          (m) =>
            `<div class="row"><div class="name">${esc(MODEL_NAMES[m.item] ?? m.item.slice(6))}${m.status === "failed" && m.detail ? `<small>${esc(m.detail)}</small>` : ""}</div>${statusHtml(m, "model")}</div>`,
        )
        .join("");
    const known = new Set(PERMS.map((p) => p.item));
    const other = items.filter((i) => !i.item.startsWith("model.") && !i.item.startsWith("permission.") && !known.has(i.item));
    $("other-wrap").hidden = other.length === 0;
    $("other").innerHTML = other
      .map((o) => {
        const note = o.status === "failed" && o.detail ? `<small>${esc(o.detail)}</small>` : "";
        return `<div class="row"><div class="name">${esc(OTHER_NAMES[o.item] ?? o.item)}${note}</div>${statusHtml(o, "model")}</div>`;
      })
      .join("");

    const pending = perms.filter((p) => !OK.has(s.setup[p.item]?.status ?? "")).length + models.filter((m) => !OK.has(m.status)).length;
    $("hint").textContent =
      s.conn === "closed" ? "The engine is not running yet." : pending ? `${pending} left` : "All set. Press the hotkey to talk.";
    $("continue").textContent = pending ? "Continue anyway" : "Continue";
  });

  $("perms").addEventListener("click", (e) => {
    const b = (e.target as HTMLElement).closest("button");
    if (b?.dataset.pane) void invoke("open_privacy_pane", { pane: b.dataset.pane });
  });
  const finish = async (done: boolean) => {
    if (done) {
      const cur = await invoke<Record<string, unknown>>("get_app_settings");
      await invoke("set_app_settings", { settings: { ...cur, first_run_done: true } });
    }
    await invoke("close_window", { label: "setup" });
  };
  $("continue").addEventListener("click", () => void finish(true));
  $("later").addEventListener("click", () => void finish(false));
}

void main();
