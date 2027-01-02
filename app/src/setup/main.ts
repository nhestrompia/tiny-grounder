// First-run: one step per screen. 1) permissions, 2) the engine and models, 3) try the shortcut.

import { viewerSource } from "../lib/source.ts";
import type { IslandState } from "../lib/store.ts";
import { accelCaps } from "../lib/accel.ts";
import { invoke, isTauri } from "../lib/tauri.ts";
import type { AppSettings } from "../lib/tauri.ts";
import { esc } from "../lib/html.ts";
import { errorText } from "../lib/errors.ts";
import { missingCount, permErrorKey, permErrorsAfterStatus, permRows, permRowsHtml, pollPerms, wirePermButtons } from "../lib/perms.ts";
import type { PermErrors, PermStatus } from "../lib/perms.ts";
import { RateMeter, setupView } from "../lib/setupPhase.ts";
import type { EngineHealth, SetupView } from "../lib/setupPhase.ts";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

interface SystemInfo {
  os: "macos" | "windows" | "linux";
  total_ram_gb: number;
}

const STEPS = ["perms", "models", "shortcut"] as const;
type Step = (typeof STEPS)[number];

async function main(): Promise<void> {
  const q = new URLSearchParams(location.search);
  const sys = await invoke<SystemInfo>("system_info");
  const os = (!isTauri() && (q.get("os") as SystemInfo["os"])) || sys.os;
  const mac = os === "macos";
  const ram = (!isTauri() && Number(q.get("ram"))) || sys.total_ram_gb;
  let app = await invoke<AppSettings>("get_app_settings");
  let step: Step = (!isTauri() && (STEPS as readonly string[]).includes(q.get("step") ?? "") ? q.get("step") : "perms") as Step;
  let perms: PermStatus | null = null;
  let permErrors: PermErrors = {};
  let health: EngineHealth | null = null;
  let waitedFrom = performance.now();
  let lastActivityAt = performance.now();
  let lastActivityKey = "";
  let actionError = "";
  let heard = "";
  let sawListening = false;
  let view: SetupView | null = null;
  const rates = new RateMeter();

  if (ram && ram < 16) {
    const el = $("ram");
    el.hidden = false;
    el.innerHTML = `<strong>This computer has ${esc(Math.round(ram))} GB of memory.</strong>Grounder Voice is built for 16 GB or more. It will run, but replies will be slower.`;
  }
  $("perms-lead").textContent = mac
    ? "Asked once. Everything runs on this computer; nothing you say leaves it."
    : "Everything runs on this computer; nothing you say leaves it.";

  const src = viewerSource();

  function renderPerms(): number {
    if (!perms) return 0;
    const html = permRowsHtml(permRows(perms), permErrors);
    const el = $("perms");
    if (el.dataset.html !== html) {
      el.dataset.html = html;
      el.innerHTML = html;
    }
    return missingCount(perms);
  }

  function renderModels(s: IslandState): void {
    rates.feed(s.setup, performance.now());
    const now = performance.now();
    const key = JSON.stringify([
      s.conn,
      s.phase,
      s.detail,
      s.engineVersion,
      Object.values(s.setup).map((i) => [i.item, i.status, i.progress, i.bytes, i.total, i.detail]),
    ]);
    if (key !== lastActivityKey) {
      lastActivityKey = key;
      lastActivityAt = now;
    }
    view = setupView(s, { health, waitedMs: now - waitedFrom, stalledMs: now - lastActivityAt, rates });
    const v = view;
    $("phase").textContent = v.line;
    $("phase").hidden = !!v.failure; // the failure box says it
    $("models-title").textContent = v.failure ? "Setup stopped" : v.ready && v.line === "Ready" ? "Models ready" : "Getting the models";
    const bar = $("total-bar");
    (bar.firstElementChild as HTMLElement).style.transform = `scaleX(${(v.progress ?? 0).toFixed(3)})`;
    bar.setAttribute("aria-valuenow", String(Math.round((v.progress ?? 0) * 100)));
    $("total-pct").textContent = v.progress == null ? "" : `${Math.round(v.progress * 100)}%`;
    (bar.parentElement as HTMLElement).hidden = v.progress == null;
    const models = $("models");
    models.hidden = v.models.length === 0;
    models.innerHTML = v.models
      .map((m) => {
        const sub = [m.role, m.size].filter(Boolean).join(" · ");
        const cls = m.state === "present" ? "ok" : m.state === "failed" ? "bad" : "";
        const detail = m.state === "failed" && m.detail ? ` <span class="off">${esc(m.detail)}</span>` : "";
        return `<div class="row"><div class="name">${esc(m.name)}${sub || detail ? `<small>${esc(sub)}${detail}</small>` : ""}</div><span class="status ${cls}">${esc(m.label)}</span></div>`;
      })
      .join("");
    $("fail").hidden = !v.failure;
    if (v.failure) {
      $("fail-msg").textContent = v.failure.message;
      $("fail-detail").textContent = v.failure.detail ?? "";
      $("fail-detail").hidden = !v.failure.detail;
    }
    $("skipnote").hidden = v.ready;
    if (!v.failure) actionError = "";
    const ae = $("action-error");
    ae.textContent = actionError;
    ae.hidden = !actionError;
  }

  function renderShortcut(s: IslandState): void {
    $("hero").replaceChildren(...accelCaps(app.hotkey, mac).map((k) => Object.assign(document.createElement("kbd"), { textContent: k })));
    $("shortcut-lead").textContent =
      app.hotkey_mode === "hold" ? "Hold the shortcut while you talk, then let go." : "Press the shortcut, then say what you want done.";
    if (s.phase === "listening" || s.phase === "hearing") sawListening = true;
    if (sawListening && s.turn) heard = s.turn;
    const tried = $("tried");
    tried.classList.toggle("ok", !!heard);
    tried.textContent = heard ? `Heard: “${heard}”` : sawListening ? "Listening…" : view && !view.ready ? "Setup isn’t finished yet, so it can’t listen." : "";
  }

  function render(): void {
    const s = src.get();
    const i = STEPS.indexOf(step);
    for (const sec of document.querySelectorAll<HTMLElement>(".step")) sec.hidden = sec.dataset.step !== step;
    document.querySelectorAll("#dots i").forEach((d, j) => d.classList.toggle("on", j === i));
    const left = renderPerms();
    renderModels(s);
    renderShortcut(s);
    const ready = !!view?.ready;
    $("back").hidden = i === 0;
    $("later").hidden = step !== "perms";
    $("skip").hidden = step !== "models" || ready;
    const next = $("next") as HTMLButtonElement;
    next.disabled = step === "models" && !ready;
    next.textContent = step === "perms" ? (left ? "Continue anyway" : "Continue") : step === "models" ? "Continue" : "Done";
  }

  const applyPerms = (st: PermStatus | null) => {
    if (!st) return;
    perms = st;
    permErrors = permErrorsAfterStatus(permErrors, permRows(st));
    render();
  };
  src.subscribe(render);
  render();
  pollPerms(applyPerms);
  // The app watches its engine process: a crash shows at once, with the log's last error.
  const pollHealth = async () => {
    health = await invoke<EngineHealth>("engine_health").catch(() => null);
    render();
  };
  void pollHealth();
  setInterval(() => document.visibilityState === "visible" && void pollHealth(), 1000);

  wirePermButtons($("perms"), {
    onAction: (action) => {
      delete permErrors[permErrorKey(action)];
      render();
    },
    onError: (action, message) => {
      permErrors = { ...permErrors, [permErrorKey(action)]: message };
      render();
    },
    after: async () => {
      const st = await invoke<PermStatus>("permission_status").catch(() => null);
      if (st) applyPerms(st);
      else render();
    },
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
  $("skip").addEventListener("click", () => go(1));
  $("retry").addEventListener("click", async () => {
    try {
      await invoke("restart_engine");
      actionError = "";
      waitedFrom = performance.now();
      lastActivityAt = performance.now();
      lastActivityKey = "";
      health = null;
      render();
      void pollHealth();
    } catch (e) {
      actionError = `Couldn’t restart the engine: ${errorText(e)}`;
      render();
    }
  });
  $("show-log").addEventListener("click", async () => {
    try {
      await invoke("reveal_engine_log");
      actionError = "";
      render();
    } catch (e) {
      actionError = `Couldn’t show the log: ${errorText(e)}`;
      render();
    }
  });
  $("change").addEventListener("click", () => void invoke("open_window", { label: "settings" }));
  window.addEventListener("focus", async () => {
    // The shortcut may have changed in Settings.
    app = await invoke<AppSettings>("get_app_settings");
    render();
  });
}

void main();
