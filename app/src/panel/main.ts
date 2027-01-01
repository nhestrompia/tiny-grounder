import { ownerSource } from "../lib/source.ts";
import type { Source } from "../lib/source.ts";
import { isBusy, isListening, islandMode, LEVEL_SAMPLES, phaseLabel } from "../lib/store.ts";
import type { IslandState } from "../lib/store.ts";
import { DoubleEsc, HotkeyGesture } from "../lib/keys.ts";
import { invoke, isTauri, listen } from "../lib/tauri.ts";
import type { AppSettings } from "../lib/tauri.ts";
import { esc } from "../lib/html.ts";

const WAVE_BARS = 18;
const MAX_STEPS = 5;

const island = document.getElementById("island") as HTMLDivElement;
const label = island.querySelector(".label") as HTMLSpanElement;
const wave = island.querySelector(".wave") as HTMLSpanElement;
const stopBtn = island.querySelector(".stop") as HTMLButtonElement;
const body = island.querySelector(".body-inner") as HTMLDivElement;

if (!isTauri()) document.body.classList.add("preview");

const bars: HTMLElement[] = [];
for (let i = 0; i < WAVE_BARS; i++) {
  const b = document.createElement("i");
  wave.appendChild(b);
  bars.push(b);
}

let idleMode: AppSettings["idle_mode"] = "pill";
type Align = "left" | "center" | "right";
let align: Align = "center";
const ALIGN: Record<AppSettings["panel_position"], Align> = {
  "top-left": "left",
  "top-center": "center",
  "top-right": "right",
};
let src: Source;
let lastBodyKey = "";
let lastRect = "";
let lastBusy = false;
let dismissedErrorAt = -1;

function bodyHtml(s: IslandState): string {
  const parts: string[] = [];
  if (s.error) {
    parts.push(`<div class="err"><div class="msg">${esc(s.error.message || "Something went wrong.")}</div>
      <div class="code">${esc(s.error.code)}</div>
      <div class="chips"><button class="chip primary" data-act="retry">Retry</button>
      <button class="chip" data-act="dismiss">Dismiss</button></div></div>`);
    return parts.join("");
  }
  if (s.result) {
    const r = s.result;
    parts.push(`<div class="result">
      ${r.answer ? `<div class="answer">${esc(r.answer)}</div>` : ""}
      <div class="summary">${esc(r.summary)}</div>
      <div class="meta">${r.verified ? `<span class="badge ok">Verified</span>` : `<span class="badge">Not verified</span>`}
      <button class="chip" data-act="undo">Undo</button></div></div>`);
    return parts.join("");
  }
  if (s.partial) parts.push(`<div class="transcript partial">${esc(s.partial)}</div>`);
  else if (s.turn) parts.push(`<div class="transcript">${esc(s.turn)}</div>`);
  if (s.steps.length) {
    // Keep the running step in view: show a window of MAX_STEPS around it.
    const runIdx = Math.max(0, s.steps.findIndex((st) => st.status === "running"));
    const start = Math.max(0, Math.min(runIdx - 1, s.steps.length - MAX_STEPS));
    const shown = s.steps.slice(start, start + MAX_STEPS);
    const rows = shown.map((st) => {
      const ev = st.status === "running" || st.status === "failed" ? st.evidence : undefined;
      return `<li class="${esc(st.status)}" data-step="${esc(st.id)}"><span class="ic" aria-hidden="true"></span>
        <span>${esc(st.label)}${ev ? `<span class="evidence">${esc(ev)}</span>` : ""}</span></li>`;
    });
    const more = s.steps.length - shown.length;
    parts.push(`<ol class="steps" aria-label="Plan">${rows.join("")}${more > 0 ? `<li class="more">+${more} more</li>` : ""}</ol>`);
  }
  if (s.ask) {
    const opts = s.ask.options
      .map((o, i) => `<button class="chip" data-act="answer" data-opt="${esc(o)}"><span class="n">${i + 1}</span>${esc(o)}</button>`)
      .join("");
    parts.push(`<div class="ask"><div class="q">${esc(s.ask.question)}</div><div class="chips">${opts}</div></div>`);
  }
  if (!parts.length && s.phase === "hearing") parts.push(`<div class="transcript partial"></div>`);
  return parts.join("");
}

const VM_LABEL: Record<string, string> = { "win-vm": "Windows VM", "mac-vm": "Mac VM" };

function resultLabel(r: NonNullable<IslandState["result"]>): string {
  if (r.outcome === "stopped") return "Stopped";
  if (r.outcome === "blocked") return "Couldn’t do it";
  if (r.outcome === "error") return "Couldn’t finish";
  return r.verified ? "Done" : "Finished";
}

function labelHtml(s: IslandState): string {
  let sub = "";
  // On a VM target (developer builds), say so while a request runs: nothing happens on this computer.
  const vm = VM_LABEL[String(s.engineSettings.target ?? "")];
  const onVm = (text: string) => (vm && isBusy(s) ? (text ? `${text} · ${vm}` : vm) : text);
  if (s.conn === "closed") sub = s.connInfo ?? "";
  else if (s.result) return esc(resultLabel(s.result));
  else if (s.error) return "Couldn’t finish";
  else if (s.phase === "acting") {
    const total = s.steps.length;
    const done = s.steps.filter((st) => st.status === "done").length;
    if (total) sub = `${Math.min(done + 1, total)} of ${total}`;
  } else if (s.detail && s.phase !== "idle") sub = s.detail;
  sub = onVm(sub);
  return `${esc(phaseLabel(s))}${sub ? `<span class="sub">${esc(sub)}</span>` : ""}`;
}

function render(state: IslandState): void {
  const s = state.error && state.error.at === dismissedErrorAt ? { ...state, error: undefined } : state;
  const mode = islandMode(s, idleMode);
  island.dataset.mode = mode;
  island.dataset.align = align;
  island.dataset.phase = s.phase;
  island.dataset.conn = s.conn;
  island.classList.toggle("busy", isBusy(s));
  island.classList.toggle("has-result", !!s.result);
  island.classList.toggle("has-error", !!s.error);
  island.setAttribute("aria-label", phaseLabel(s));

  const key = JSON.stringify([s.error, s.result, s.partial, s.turn, s.steps, s.ask, s.phase, s.conn, s.connInfo, s.detail, s.engineSettings.target]);
  if (key !== lastBodyKey) {
    lastBodyKey = key;
    label.innerHTML = labelHtml(s);
    body.innerHTML = bodyHtml(s);
  }
  // Waveform: newest samples on the right.
  const lv = s.levels.slice(LEVEL_SAMPLES - WAVE_BARS);
  for (let i = 0; i < WAVE_BARS; i++) bars[i].style.transform = `scaleY(${(0.12 + Math.min(1, lv[i] * 1.4) * 0.88).toFixed(3)})`;

  // Esc Esc is grabbed globally only while a task runs; tell the shell whenever that flips (not on mode changes:
  // the island is already expanded while hearing, before the task is busy).
  const busy = isBusy(s);
  if (busy !== lastBusy) {
    lastBusy = busy;
    void invoke("set_panel_busy", { busy }).catch(() => {});
  }
  sizeIsland(mode);
}

function sizeIsland(mode: string): void {
  if (mode === "expanded") island.style.setProperty("--h", `${34 + body.scrollHeight}px`);
  else island.style.removeProperty("--h");
  requestAnimationFrame(reportHitRect);
}

/** The native window ignores the mouse everywhere except over the island (see panel.rs). */
function reportHitRect(): void {
  const mode = island.dataset.mode;
  // Use the target size, not the mid-animation size, so the controls are live as soon as they show.
  const w = mode === "expanded" ? 392 : 136;
  const h = parseFloat(getComputedStyle(island).getPropertyValue("--h")) || 34;
  const x = align === "left" ? 0 : align === "right" ? window.innerWidth - w : (window.innerWidth - w) / 2;
  const rects = mode === "hidden" ? [] : [{ x, y: 8, w, h }];
  const k = JSON.stringify(rects);
  if (k === lastRect) return;
  lastRect = k;
  void invoke("set_hit_rects", { rects }).catch(() => {});
}

new ResizeObserver(() => sizeIsland(island.dataset.mode ?? "")).observe(body);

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

async function main(): Promise<void> {
  try {
    const settings = await invoke<AppSettings>("get_app_settings");
    if (settings) {
      idleMode = settings.idle_mode;
      align = ALIGN[settings.panel_position] ?? "center";
    }
  } catch {
    /* defaults */
  }
  src = await ownerSource();
  src.subscribe(render);

  const gesture = new HotkeyGesture((a) => {
    const s = src.get();
    if (a.kind === "toggle") src.send({ type: "listen", on: !isListening(s) });
    else src.send({ type: "ptt", down: a.down });
  });
  const escs = new DoubleEsc();
  await listen<{ state: "pressed" | "released" }>("hotkey", (p) =>
    p.state === "pressed" ? gesture.pressed(Date.now()) : gesture.released(Date.now()),
  );
  await listen("esc", () => {
    if (escs.press(Date.now())) src.send({ type: "stop" });
  });
  await listen<{ action: string }>("tray", (p) => {
    if (p.action === "listen") src.send({ type: "listen", on: !isListening(src.get()) });
  });
  await listen<AppSettings>("app-settings", (s) => {
    idleMode = s.idle_mode;
    align = ALIGN[s.panel_position] ?? "center";
    lastRect = "";
    render(src.get());
  });
  await listen("before-quit", () => src.send({ type: "shutdown" }));
  (window as unknown as { __island: Source }).__island = src;
}

void main();
