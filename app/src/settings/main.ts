import { viewerSource } from "../lib/source.ts";
import { accelFromEvent, accelLabel } from "../lib/accel.ts";
import { invoke } from "../lib/tauri.ts";
import type { AppSettings } from "../lib/tauri.ts";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

interface SystemInfo {
  os: "macos" | "windows" | "linux";
  total_ram_gb: number;
  arch: string;
  app_version?: string;
  default_hotkey?: string;
}

interface Boot {
  mock_engine: boolean;
  dev_target: string | null;
  local_confirmed: boolean;
  log_dir: string | null;
}

const VM_NAMES: Record<string, string> = { "mac-vm": "Mac VM (developer)", "win-vm": "Windows VM (developer)" };

const src = viewerSource();
let app: AppSettings;
let sys: SystemInfo;
let boot: Boot = { mock_engine: false, dev_target: null, local_confirmed: false, log_dir: null };
/** The select shows "This computer" but the user has not confirmed yet. */
let confirming = false;
let recording = false;
let versionClicks = 0;

async function saveApp(patch: Partial<AppSettings>): Promise<void> {
  app = await invoke<AppSettings>("set_app_settings", { settings: { ...app, ...patch } });
  renderApp();
}

function renderApp(): void {
  const mac = sys.os === "macos";
  const hk = $("hotkey");
  hk.textContent = recording ? "Press keys…" : accelLabel(app.hotkey, mac);
  hk.classList.toggle("recording", recording);
  ($("position") as HTMLSelectElement).value = app.panel_position;
  for (const r of document.querySelectorAll<HTMLInputElement>('input[name="idle"]')) r.checked = r.value === app.idle_mode;
  ($("login") as HTMLInputElement).checked = app.launch_at_login;
  const dev = app.developer || boot.dev_target != null;
  $("dev").hidden = !dev;
  const target = $("target") as HTMLSelectElement;
  const hasVm = target.options.length > 1;
  if (dev && !hasVm) {
    for (const [v, name] of Object.entries(VM_NAMES)) target.add(new Option(name, v));
  } else if (!dev && hasVm) {
    while (target.options.length > 1) target.remove(1);
  }
}

/** Show the engine's target in the select, unless the user is in the middle of confirming "This computer". */
function syncTarget(es: Record<string, unknown>): void {
  const target = $("target") as HTMLSelectElement;
  if (!confirming && document.activeElement !== target && typeof es.target === "string") {
    if ([...target.options].some((o) => o.value === es.target)) target.value = es.target;
  }
  $("local-confirm").hidden = !confirming;
  const v = confirming ? "local" : target.value;
  $("target-note").textContent =
    v === "local"
      ? confirming
        ? "Not switched yet: confirm below."
        : "The agent acts on this computer."
      : `The agent acts on the ${VM_NAMES[v]?.replace(" (developer)", "") ?? "VM"}, not on this computer.`;
}

function renderEngine(): void {
  const s = src.get();
  const line = $("engine-line");
  if (s.conn === "open" || s.conn === "mock")
    line.textContent = `Engine ${s.engineVersion ?? ""} connected${s.conn === "mock" ? " (mock)" : ""}.`;
  else if (s.conn === "incompatible") line.textContent = `This engine needs a newer app. ${s.connInfo ?? ""}`;
  else line.textContent = s.conn === "closed" ? `Engine offline: ${s.connInfo ?? "starting"}. Retrying…` : "Connecting to the engine…";

  const es = s.engineSettings;
  const mic = $("mic") as HTMLSelectElement;
  const devices = micDevices(s.engineOptions.mic_device);
  const key = devices.map((d) => d.value).join("\n");
  if (mic.dataset.key !== key) {
    mic.dataset.key = key;
    mic.replaceChildren(...devices.map((d) => new Option(d.label, d.value)));
  }
  if (document.activeElement !== mic) mic.value = micValue(es.mic_device, devices);
  const voice = $("voice") as HTMLInputElement;
  if (document.activeElement !== voice) voice.checked = es.voice_replies === true;
  syncTarget(es);
}

interface MicOption {
  /** The select's value: "" for the OS default, else the device name (stable across restarts). */
  value: string;
  label: string;
  /** What to send as settings.mic_device. */
  send: string | number | null;
  index?: number;
}

/** options.mic_device: null (the OS default) and devices as {index, name, default}, names or indexes. */
function micDevices(raw: unknown[] | undefined): MicOption[] {
  const out: MicOption[] = [{ value: "", label: "System default", send: null }];
  for (const d of raw ?? []) {
    if (d === null) continue;
    if (typeof d === "string" || typeof d === "number") out.push({ value: String(d), label: String(d), send: d });
    else if (typeof d === "object") {
      const o = d as { index?: unknown; name?: unknown; default?: unknown };
      if (typeof o.name !== "string") continue;
      const label = o.default === true ? `${o.name} (current default)` : o.name;
      out.push({ value: o.name, label, send: o.name, index: typeof o.index === "number" ? o.index : undefined });
    }
  }
  return out;
}

function micValue(cur: unknown, devices: MicOption[]): string {
  if (cur == null) return "";
  const hit = devices.find((d) => d.value === String(cur) || (typeof cur === "number" && d.index === cur));
  return hit?.value ?? "";
}

/** Resolves after the connection dropped and came back (the engine restarted), or after `ms`. */
function reconnected(ms: number): Promise<void> {
  return new Promise((resolve) => {
    let dropped = false;
    const t = setTimeout(done, ms);
    const un = src.subscribe((s) => {
      if (s.conn !== "open") dropped = true;
      else if (dropped) done();
    });
    function done() {
      clearTimeout(t);
      un();
      resolve();
    }
  });
}

async function main(): Promise<void> {
  [app, sys, boot] = await Promise.all([
    invoke<AppSettings>("get_app_settings"),
    invoke<SystemInfo>("system_info"),
    invoke<Boot>("app_boot").catch(() => boot),
  ]);
  $("version").textContent = `Grounder Voice ${sys.app_version ?? ""}`.trim();
  renderApp();
  src.subscribe(renderEngine);
  src.send({ type: "settings", get: true });

  $("hotkey-record").addEventListener("click", () => {
    recording = !recording;
    renderApp();
    void invoke("pause_hotkey", { paused: recording });
  });
  $("hotkey-reset").addEventListener("click", () => {
    recording = false;
    void invoke("pause_hotkey", { paused: false });
    void saveApp({ hotkey: sys.default_hotkey ?? (sys.os === "macos" ? "Alt+Space" : "Control+Alt+Space") });
  });
  window.addEventListener("keydown", (e) => {
    if (!recording) return;
    e.preventDefault();
    if (e.key === "Escape") {
      recording = false;
      void invoke("pause_hotkey", { paused: false });
      renderApp();
      return;
    }
    const accel = accelFromEvent(e);
    if (!accel) return;
    recording = false;
    void invoke("pause_hotkey", { paused: false });
    void saveApp({ hotkey: accel });
  });

  $("mic").addEventListener("change", (e) => {
    const v = (e.target as HTMLSelectElement).value;
    const opt = micDevices(src.get().engineOptions.mic_device).find((d) => d.value === v);
    src.send({ type: "settings", set: { mic_device: opt ? opt.send : null } });
  });
  $("voice").addEventListener("change", (e) =>
    src.send({ type: "settings", set: { voice_replies: (e.target as HTMLInputElement).checked } }),
  );
  // Picking "This computer" never switches at once: the user confirms that the agent may drive this computer.
  // A developer build's engine also runs with --no-local until then, so confirming restarts it without that flag.
  $("target").addEventListener("change", (e) => {
    const v = (e.target as HTMLSelectElement).value;
    if (v === "local") {
      confirming = true;
      renderEngine();
      ($("local-yes") as HTMLButtonElement).focus();
      return;
    }
    confirming = false;
    void invoke("confirm_local_target", { confirmed: false }).catch(() => {});
    src.send({ type: "settings", set: { target: v } });
    renderEngine();
  });
  $("local-yes").addEventListener("click", async () => {
    confirming = false;
    renderEngine();
    let restarted = false;
    try {
      await invoke("confirm_local_target", { confirmed: true });
      restarted = boot.dev_target != null && !boot.mock_engine;
    } catch {
      /* saving failed; the engine still decides */
    }
    // A developer build restarts the engine on this computer (--target local); save the choice once the new
    // engine is connected, so it sticks across restarts.
    if (restarted) await reconnected(20000);
    src.send({ type: "settings", set: { target: "local" } });
  });
  $("local-no").addEventListener("click", () => {
    confirming = false;
    ($("target") as HTMLSelectElement).value = String(src.get().engineSettings.target ?? boot.dev_target ?? "local");
    renderEngine();
  });
  $("position").addEventListener("change", (e) =>
    void saveApp({ panel_position: (e.target as HTMLSelectElement).value as AppSettings["panel_position"] }),
  );
  for (const r of document.querySelectorAll<HTMLInputElement>('input[name="idle"]'))
    r.addEventListener("change", () => void saveApp({ idle_mode: r.value as AppSettings["idle_mode"] }));
  $("login").addEventListener("change", (e) => void saveApp({ launch_at_login: (e.target as HTMLInputElement).checked }));
  // Hidden developer section: click the version five times.
  $("version").addEventListener("click", () => {
    if (++versionClicks >= 5) {
      versionClicks = 0;
      void saveApp({ developer: !app.developer });
    }
  });
  $("open-setup").addEventListener("click", () => void invoke("open_window", { label: "setup" }));
}

void main();
