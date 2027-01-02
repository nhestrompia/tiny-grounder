import { viewerSource } from "../lib/source.ts";
import { accelCaps, accelFromEvent, accelLabel, shortcutConflict } from "../lib/accel.ts";
import { invoke } from "../lib/tauri.ts";
import type { AppSettings } from "../lib/tauri.ts";
import { permErrorKey, permErrorsAfterStatus, permRows, permRowsHtml, pollPerms, wirePermButtons } from "../lib/perms.ts";
import type { PermErrors, PermStatus } from "../lib/perms.ts";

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
/** Why the last shortcut was refused (a system shortcut, or the OS would not register it). */
let hotkeyMsg = "";

async function saveApp(patch: Partial<AppSettings>): Promise<boolean> {
  try {
    app = await invoke<AppSettings>("set_app_settings", { settings: { ...app, ...patch } });
    return true;
  } catch (e) {
    if ("hotkey" in patch) hotkeyMsg = String(e);
    return false;
  } finally {
    renderApp();
  }
}

function defaultHotkey(): string {
  return sys.default_hotkey ?? (sys.os === "macos" ? "Alt+Space" : "Control+Alt+Space");
}

function setRecording(on: boolean): void {
  if (recording === on) return;
  recording = on;
  if (on) hotkeyMsg = "";
  // Release the live hotkey while recording so the keypress reaches this window.
  void invoke("pause_hotkey", { paused: on });
  renderApp();
}

async function tryHotkey(accel: string): Promise<void> {
  const mac = sys.os === "macos";
  const taken = shortcutConflict(accel, mac);
  if (taken) {
    hotkeyMsg = `${accelLabel(accel, mac)} is used by ${taken}. Try another.`;
    renderApp();
    return;
  }
  setRecording(false);
  if (accel === app.hotkey) return;
  if (await saveApp({ hotkey: accel })) hotkeyMsg = "";
  renderApp();
}

function renderApp(): void {
  const mac = sys.os === "macos";
  const hk = $("hotkey");
  hk.innerHTML = "";
  if (recording) hk.textContent = "Type a shortcut";
  else for (const k of accelCaps(app.hotkey, mac)) hk.append(Object.assign(document.createElement("kbd"), { textContent: k }));
  hk.classList.toggle("recording", recording);
  hk.setAttribute("aria-pressed", String(recording));
  // While recording (or after a refused shortcut) the link backs out; otherwise it resets to the default.
  const reset = $("hotkey-reset");
  reset.textContent = recording ? "Cancel" : "Reset";
  reset.hidden = !recording && app.hotkey === defaultHotkey();
  $("hotkey-msg").textContent = hotkeyMsg;
  $("hotkey-msg-row").hidden = !hotkeyMsg;
  for (const r of document.querySelectorAll<HTMLInputElement>('input[name="mode"]')) r.checked = r.value === (app.hotkey_mode ?? "toggle");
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
  if (confirming) {
    ($("advanced") as HTMLDetailsElement).open = true;
    requestAnimationFrame(() => $("local-confirm").scrollIntoView({ block: "nearest" }));
  }
}

function renderEngine(): void {
  const s = src.get();
  const line = $("engine-line");
  const ok = s.conn === "open" || s.conn === "mock";
  line.dataset.state = ok ? "ok" : s.conn === "connecting" ? "wait" : "bad";
  if (ok) line.textContent = `Engine ${s.engineVersion ?? ""} connected${s.conn === "mock" ? " (mock)" : ""}`.replace("  ", " ");
  else if (s.conn === "incompatible") line.textContent = "This engine needs a newer app";
  else line.textContent = s.conn === "closed" ? "Engine offline, retrying" : "Connecting…";
  line.title = s.connInfo ?? "";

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
  let permStatus: PermStatus | null = null;
  let permErrors: PermErrors = {};
  const renderPerms = () => {
    if (!permStatus) return;
    const html = permRowsHtml(permRows(permStatus), permErrors);
    const el = $("perms");
    el.hidden = html === "";
    if (el.dataset.html !== html) {
      el.dataset.html = html;
      el.innerHTML = html;
    }
  };
  const showPerms = (st: PermStatus | null) => {
    if (!st) return;
    permStatus = st;
    permErrors = permErrorsAfterStatus(permErrors, permRows(st));
    renderPerms();
  };
  pollPerms(showPerms);
  wirePermButtons($("perms"), {
    onAction: (action) => {
      delete permErrors[permErrorKey(action)];
      renderPerms();
    },
    onError: (action, message) => {
      permErrors = { ...permErrors, [permErrorKey(action)]: message };
      renderPerms();
    },
    after: async () => {
      const st = await invoke<PermStatus>("permission_status").catch(() => null);
      if (st) showPerms(st);
      else renderPerms();
    },
  });
  src.send({ type: "settings", get: true });

  $("hotkey").addEventListener("click", () => setRecording(!recording));
  $("hotkey").addEventListener("blur", () => setRecording(false));
  // Opening Advanced keeps it in view in the small window.
  $("advanced").addEventListener("toggle", () => {
    if (($("advanced") as HTMLDetailsElement).open) $("advanced").scrollIntoView({ block: "nearest" });
  });
  // mousedown keeps the recorder from blurring first.
  $("hotkey-reset").addEventListener("mousedown", (e) => e.preventDefault());
  $("hotkey-reset").addEventListener("click", () => {
    if (recording) {
      hotkeyMsg = "";
      setRecording(false);
    } else void tryHotkey(defaultHotkey());
  });
  window.addEventListener("keydown", (e) => {
    if (!recording) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.key === "Escape" && !e.altKey && !e.ctrlKey && !e.metaKey) {
      setRecording(false);
      return;
    }
    const accel = accelFromEvent(e);
    if (accel) void tryHotkey(accel);
  });
  for (const r of document.querySelectorAll<HTMLInputElement>('input[name="mode"]'))
    r.addEventListener("change", () => void saveApp({ hotkey_mode: r.value as AppSettings["hotkey_mode"] }));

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
