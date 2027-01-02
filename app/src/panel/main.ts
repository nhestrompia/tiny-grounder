import { ownerSource } from "../lib/source.ts";
import type { Source } from "../lib/source.ts";
import { isBusy, isListening, islandMode, LEVEL_SAMPLES, phaseLabel, resultText } from "../lib/store.ts";
import type { IslandMode, IslandState } from "../lib/store.ts";
import { DoubleEsc, HotkeyGesture } from "../lib/keys.ts";
import type { HotkeyMode } from "../lib/keys.ts";
import { invoke, isTauri, listen } from "../lib/tauri.ts";
import type { AppSettings } from "../lib/tauri.ts";
import { esc } from "../lib/html.ts";
import { Spring } from "../lib/spring.ts";
import { setupView } from "../lib/setupPhase.ts";
import type { EngineHealth } from "../lib/setupPhase.ts";
import { islandLayout, previewGeometry, WINDOW_W } from "../lib/geometry.ts";
import type { Geometry, Size } from "../lib/geometry.ts";

const WAVE_BARS = 5;
/** After a hotkey press while the engine is not ready, say why for this long. */
const POKE_MS = 4000;

const island = document.getElementById("island") as HTMLDivElement;
const wave = island.querySelector(".wave") as HTMLSpanElement;
const stopBtn = island.querySelector(".stop") as HTMLButtonElement;
const body = island.querySelector(".body-inner") as HTMLDivElement;
const live = document.getElementById("live") as HTMLDivElement;

const preview = !isTauri();
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

const bars: HTMLElement[] = [];
for (let i = 0; i < WAVE_BARS; i++) {
  const b = document.createElement("i");
  wave.appendChild(b);
  bars.push(b);
}

let geo: Geometry = previewGeometry(new URLSearchParams(location.search), innerWidth);
let hotkeyMode: HotkeyMode = "toggle";
let src: Source;
let lastBodyKey = "";
let lastRect = "";
let lastBusy = false;
let dismissedErrorAt = -1;
let pokedAt = -Infinity;
/** The app's view of its engine process, read when the shortcut is pressed before the engine is ready. */
let pokeHealth: EngineHealth | null = null;
let pokeTimer: ReturnType<typeof setTimeout> | undefined;

// ---- shape motion: one critically damped spring per dimension, retargeted from the live value ----

const springs = { w: new Spring(geo.notch_w), h: new Spring(geo.notch_h), r: new Spring(10) };
let target: Size = { w: geo.notch_w, h: geo.notch_h, r: 10, band: geo.notch_h, gap: geo.notch_w, ear: 6, visible: false };
let raf = 0;
let lastT = 0;

/** The island's centre in window coordinates (the window is WINDOW_W wide, centred on the notch if it can be). */
function centerX(): number {
  if (preview) return geo.center_x;
  const left = Math.min(Math.max(geo.center_x - WINDOW_W / 2, 0), Math.max(geo.screen_w - WINDOW_W, 0));
  return geo.center_x - left;
}

function paint(): void {
  const w = springs.w.value;
  const h = Math.max(0, springs.h.value);
  const cx = centerX();
  island.style.width = `${w.toFixed(2)}px`;
  island.style.height = `${h.toFixed(2)}px`;
  island.style.left = `${(cx - w / 2).toFixed(2)}px`;
  // Radii never exceed what the shape can hold mid-flight.
  island.style.setProperty("--r", `${Math.max(0, Math.min(springs.r.value, h / 2, w / 2)).toFixed(2)}px`);
  island.style.setProperty("--ear", `${Math.min(target.ear, h / 2).toFixed(2)}px`);
}

function tick(t: number): void {
  const dt = lastT ? Math.min((t - lastT) / 1000, 1 / 30) : 1 / 60;
  lastT = t;
  const moving = [springs.w.step(dt), springs.h.step(dt), springs.r.step(dt)].some(Boolean);
  paint();
  raf = moving ? requestAnimationFrame(tick) : 0;
  if (!moving) lastT = 0;
}

function animateTo(next: Size): void {
  target = next;
  island.style.setProperty("--band", `${next.band}px`);
  island.style.setProperty("--gap", `${next.gap}px`);
  island.style.opacity = next.visible ? "1" : "0";
  if (reducedMotion.matches) {
    // No travel: the shape changes in place and the contents cross-fade (CSS).
    springs.w.jump(next.w);
    springs.h.jump(next.h);
    springs.r.jump(next.r);
    paint();
    return;
  }
  springs.w.retarget(next.w);
  springs.h.retarget(next.h);
  springs.r.retarget(next.r);
  if (!raf) raf = requestAnimationFrame(tick);
}

// ---- contents ----

const VM_LABEL: Record<string, string> = { "win-vm": "Windows VM", "mac-vm": "Mac VM" };

function resultWord(r: NonNullable<IslandState["result"]>): string {
  if (r.outcome === "stopped") return "Stopped";
  if (r.outcome === "blocked") return "Couldn’t do it";
  if (r.outcome === "error") return "Couldn’t finish";
  return r.verified ? "Done" : "Finished";
}

/** The state in words, for screen readers (the island itself shows only the accent dot). */
function wordFor(s: IslandState): string {
  if (s.error) return "Problem";
  if (s.result) return resultWord(s.result);
  if (s.ask) return "Question";
  return phaseLabel(s);
}

function progressHtml(s: IslandState): string {
  const total = s.steps.length;
  if (!total) return ""; // no plan yet: the step line says "Thinking", no looping bar
  const done = s.steps.filter((st) => st.status === "done" || st.status === "skipped").length;
  const running = s.steps.some((st) => st.status === "running") ? 0.5 : 0;
  const p = Math.min(1, (done + running) / total);
  return `<div class="progress" role="progressbar" aria-label="Progress" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done}"><i style="transform:scaleX(${p.toFixed(3)})"></i></div>`;
}

function bodyHtml(s: IslandState, poked: boolean): string {
  if (s.error) {
    return `<div class="line said">${esc(s.error.message || "Something went wrong.")}</div>
      <div class="pills"><button class="pill primary" data-act="retry">Retry</button><button class="pill" data-act="dismiss">Dismiss</button></div>`;
  }
  if (s.result) {
    const r = s.result;
    const text = resultText(r);
    const undo = r.outcome !== "stopped" && r.outcome !== "blocked" && r.outcome !== "error";
    return `<div class="result"><div class="line said">${esc(text)}</div>${undo ? `<button class="link" data-act="undo">Undo</button>` : ""}</div>`;
  }
  if (poked) {
    if (s.conn === "incompatible")
      return `<div class="line said">This engine needs a newer app.</div><div class="line sub">Update Grounder Voice.</div>`;
    // Setup not finished (or skipped in First-run): the same line and progress First-run shows.
    const v = setupView(s, { health: pokeHealth, waitedMs: performance.now() - pokedAt, stalledMs: 0 });
    if (v.failure)
      return `<div class="line said">${esc(v.failure.message)}</div>${v.failure.detail ? `<div class="line sub">${esc(v.failure.detail)}</div>` : ""}`;
    const bar =
      v.progress != null && !v.ready
        ? `<div class="progress" aria-hidden="true"><i style="transform:scaleX(${v.progress.toFixed(3)})"></i></div>`
        : "";
    return `<div class="line said">Setting up…</div><div class="line step">${esc(v.line)}</div>${bar}`;
  }
  const parts: string[] = [];
  if (s.partial) parts.push(`<div class="line said partial">${esc(s.partial)}</div>`);
  else if (s.turn) parts.push(`<div class="line said${s.ask ? " context" : ""}">${esc(s.turn)}</div>`);
  if (s.ask) {
    const opts = s.ask.options.slice(0, 3).map((o) => `<button class="pill" data-act="answer" data-opt="${esc(o)}">${esc(o)}</button>`);
    parts.push(`<div class="q">${esc(s.ask.question)}</div><div class="pills">${opts.join("")}</div>`);
    return parts.join("");
  }
  if (isBusy(s)) {
    const run = s.steps.find((st) => st.status === "running") ?? s.steps.find((st) => st.status === "pending");
    const label = run?.label ?? (s.phase === "speaking" ? "Answering" : "Thinking");
    const vm = VM_LABEL[String(s.engineSettings.target ?? "")];
    parts.push(`<div class="line step">${esc(label)}${vm ? `<span class="where"> · on the ${esc(vm)}</span>` : ""}</div>`);
    parts.push(progressHtml(s));
  }
  return parts.join("");
}

/** What a screen reader announces: the state word and the one line that matters, no button labels. */
function liveText(s: IslandState): string {
  const main = s.error?.message ?? (s.result ? resultText(s.result) : s.ask?.question ?? (s.partial || s.turn));
  return [wordFor(s), main].filter(Boolean).join(". ");
}

function effective(state: IslandState): IslandState {
  return state.error && state.error.at === dismissedErrorAt ? { ...state, error: undefined } : state;
}

function isPoked(s: IslandState): boolean {
  const notReady = s.conn === "closed" || s.conn === "incompatible" || s.phase === "starting";
  return notReady && performance.now() - pokedAt < POKE_MS;
}

function render(state: IslandState): void {
  const s = effective(state);
  const poked = isPoked(s);
  let mode: IslandMode = islandMode(s);
  if (mode === "idle" && poked) mode = "card";
  const mic = s.phase === "listening" || s.phase === "hearing";
  const busy = isBusy(s);

  island.dataset.mode = mode;
  island.dataset.kind = geo.kind;
  island.dataset.phase = s.phase;
  island.dataset.conn = s.conn;
  island.classList.toggle("mic", mic && !s.result && !s.error);
  island.classList.toggle("busy", busy && !s.result && !s.error);
  island.classList.toggle("ok", !!s.result && s.result.verified && s.result.outcome !== "stopped");
  const setupFailed = poked && !!setupView(s, { health: pokeHealth, waitedMs: performance.now() - pokedAt, stalledMs: 0 }).failure;
  island.classList.toggle("bad", !!s.error || s.result?.outcome === "error" || s.result?.outcome === "blocked" || setupFailed);

  const key = JSON.stringify([mode, poked, poked && s.setup, pokeHealth, s.error, s.result, s.partial, s.turn, s.steps, s.ask, s.phase, s.conn, s.connInfo, s.detail, s.engineSettings.target]);
  if (key !== lastBodyKey) {
    lastBodyKey = key;
    body.innerHTML = mode === "card" ? bodyHtml(s, poked) : "";
    live.textContent = mode === "idle" ? "" : liveText(s);
  }

  // Waveform: the newest samples, mirrored around the middle bar.
  const lv = s.levels.slice(LEVEL_SAMPLES - 3);
  const amp = [lv[0], lv[1], lv[2], lv[1], lv[0]];
  for (let i = 0; i < WAVE_BARS; i++) bars[i].style.transform = `scaleY(${(0.25 + Math.min(1, (amp[i] ?? 0) * 1.6) * 0.75).toFixed(3)})`;

  // Esc Esc is grabbed globally only while a task runs; tell the shell whenever that flips.
  if (busy !== lastBusy) {
    lastBusy = busy;
    void invoke("set_panel_busy", { busy }).catch(() => {});
  }
  layout(mode);
}

function layout(mode: IslandMode): void {
  const contentH = mode === "card" ? body.scrollHeight : 0;
  const next = islandLayout(geo, mode, contentH);
  const same = next.w === target.w && next.h === target.h && next.r === target.r && next.visible === target.visible;
  if (!same || next.band !== target.band) animateTo(next);
  reportHitRect(next);
}

/** The native window ignores the mouse everywhere except over the shape (see panel.rs). */
function reportHitRect(t: Size): void {
  const cx = centerX();
  // The target size, not the mid-flight one, so the controls are live as soon as they show.
  const rects = t.visible && island.dataset.mode !== "idle" ? [{ x: cx - t.w / 2, y: 0, w: t.w, h: t.h }] : [];
  const k = JSON.stringify(rects);
  if (k === lastRect) return;
  lastRect = k;
  void invoke("set_hit_rects", { rects }).catch(() => {});
}

new ResizeObserver(() => layout((island.dataset.mode as IslandMode) ?? "idle")).observe(body);

island.addEventListener("click", (e) => {
  const t = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
  if (!t) return;
  const s = src.get();
  switch (t.dataset.act) {
    case "answer":
      if (s.ask) src.send({ type: "answer", id: s.ask.id, option: t.dataset.opt });
      break;
    case "undo":
      src.send({ type: "undo" });
      break;
    case "retry":
      if (s.turn) src.send({ type: "text", request: s.turn });
      else src.send({ type: "listen", on: true });
      break;
    case "dismiss":
      if (s.error) dismissedErrorAt = s.error.at;
      render(src.get());
      break;
  }
});
stopBtn.addEventListener("click", () => src.send({ type: "stop" }));

function setGeometry(g: Geometry): void {
  geo = g;
  lastRect = "";
  target = { ...target, w: -1 }; // force a re-layout from the live value
  render(src.get());
}

function buildPreview(): void {
  // A stand-in desktop: the menu bar, and the camera housing when the geometry has one.
  document.body.classList.add("preview");
  if (geo.kind === "edge") return;
  const bar = document.createElement("div");
  bar.className = "fake-bar";
  bar.style.height = `${geo.bar_h}px`;
  bar.innerHTML = `<b></b><span>Finder</span><span>File</span><span>Edit</span><span>View</span><span>Go</span><span class="right"><span>Wed 09:41</span></span>`;
  bar.firstElementChild!.textContent = "";
  document.body.prepend(bar);
  if (geo.kind === "notch") {
    const n = document.createElement("div");
    n.className = "fake-notch";
    Object.assign(n.style, {
      left: `${geo.center_x - geo.notch_w / 2}px`,
      width: `${geo.notch_w}px`,
      height: `${geo.notch_h}px`,
      borderRadius: "0 0 10px 10px",
    });
    document.body.prepend(n);
  }
}

/** The shortcut was pressed: if the engine isn't ready, the island says why for a few seconds. */
function poke(): void {
  pokedAt = performance.now();
  clearTimeout(pokeTimer);
  pokeTimer = setTimeout(() => render(src.get()), POKE_MS + 20);
  render(src.get());
  const s = src.get();
  if (s.conn !== "open" && s.conn !== "mock") {
    void invoke<EngineHealth>("engine_health")
      .then((h) => {
        pokeHealth = h ?? null;
        render(src.get());
      })
      .catch(() => {});
  }
}

async function main(): Promise<void> {
  try {
    const settings = await invoke<AppSettings>("get_app_settings");
    if (settings?.hotkey_mode) hotkeyMode = settings.hotkey_mode;
  } catch {
    /* defaults */
  }
  if (!preview) {
    const g = await invoke<Geometry | null>("island_geometry").catch(() => null);
    if (g) geo = g;
  } else buildPreview();
  springs.w.jump(geo.kind === "notch" ? geo.notch_w : 120);
  springs.h.jump(geo.kind === "notch" ? geo.notch_h : 0);
  paint();

  src = await ownerSource();
  src.subscribe(render);

  const gesture = new HotkeyGesture(
    (a) => {
      const s = src.get();
      if (a.kind === "toggle") src.send({ type: "listen", on: !isListening(s) });
      else src.send({ type: "ptt", down: a.down });
    },
    () => hotkeyMode,
  );
  const escs = new DoubleEsc();
  await listen<{ state: "pressed" | "released" }>("hotkey", (p) => {
    if (p.state === "pressed") {
      poke();
      gesture.pressed();
    } else gesture.released();
  });
  await listen("esc", () => {
    if (escs.press(Date.now())) src.send({ type: "stop" });
  });
  await listen<{ action: string }>("tray", (p) => {
    if (p.action === "listen") src.send({ type: "listen", on: !isListening(src.get()) });
  });
  await listen<AppSettings>("app-settings", (s) => {
    if (s.hotkey_mode) hotkeyMode = s.hotkey_mode;
  });
  await listen<Geometry>("island-geometry", setGeometry);
  await listen("before-quit", () => src.send({ type: "shutdown" }));
  (window as unknown as { __island: Source; __poke: () => void }).__island = src;
  // Browser tests: behave as if the hotkey had just been pressed.
  (window as unknown as { __poke: () => void }).__poke = poke;
}

void main();
