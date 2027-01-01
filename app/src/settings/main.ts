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

const src = viewerSource();
let app: AppSettings;
let sys: SystemInfo;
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
  $("dev").hidden = !app.developer;
  const target = $("target") as HTMLSelectElement;
  const hasVm = target.options.length > 1;
  if (app.developer && !hasVm) {
    target.add(new Option("Mac VM (developer)", "mac-vm"));
    target.add(new Option("Windows VM (developer)", "windows-vm"));
  } else if (!app.developer && hasVm) {
    while (target.options.length > 1) target.remove(1);
  }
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
  const devices = Array.isArray(es.mic_devices) ? (es.mic_devices as string[]) : ["default"];
  const want = typeof es.mic_device === "string" ? es.mic_device : "default";
  const key = devices.join("\n");
  if (mic.dataset.key !== key) {
    mic.dataset.key = key;
    mic.replaceChildren(...devices.map((d) => new Option(d === "default" ? "System default" : d, d)));
  }
  if (document.activeElement !== mic) mic.value = want;
  const voice = $("voice") as HTMLInputElement;
  if (document.activeElement !== voice) voice.checked = es.voice_replies !== false;
  const target = $("target") as HTMLSelectElement;
  if (document.activeElement !== target && typeof es.target === "string") {
    if ([...target.options].some((o) => o.value === es.target)) target.value = es.target;
  }
  $("target-note").textContent =
    target.value === "local" ? "The agent acts on this computer." : `The agent acts on the ${target.selectedOptions[0]?.text ?? "VM"}.`;
}

async function main(): Promise<void> {
  [app, sys] = await Promise.all([invoke<AppSettings>("get_app_settings"), invoke<SystemInfo>("system_info")]);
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

  $("mic").addEventListener("change", (e) =>
    src.send({ type: "settings", set: { mic_device: (e.target as HTMLSelectElement).value } }),
  );
  $("voice").addEventListener("change", (e) =>
    src.send({ type: "settings", set: { voice_replies: (e.target as HTMLInputElement).checked } }),
  );
  $("target").addEventListener("change", (e) => {
    src.send({ type: "settings", set: { target: (e.target as HTMLSelectElement).value } });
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
