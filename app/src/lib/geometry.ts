// The island's shape for each mode, from the screen geometry the shell reports (src-tauri/src/notch.rs).
// Pure, so the sizes are unit-tested.

import type { IslandMode } from "./store.ts";

/** Mirrors notch::Geometry (logical px). */
export interface Geometry {
  kind: "notch" | "menubar" | "edge";
  notch_w: number;
  notch_h: number;
  bar_h: number;
  center_x: number;
  screen_x: number;
  screen_y: number;
  screen_w: number;
  screen_h: number;
}

/** The target shape: size, bottom radius, the band beside the camera, the camera gap, the top fillets. */
export interface Size {
  w: number;
  h: number;
  r: number;
  band: number;
  gap: number;
  ear: number;
  visible: boolean;
}

/** The native window (panel.rs WIDTH x HEIGHT); the shape animates inside it. */
export const WINDOW_W = 480;
export const WINDOW_H = 240;
/** Each side of the camera while listening: room for the waveform or the mic dot. */
export const WING = 58;
export const CARD_W = 380;
/** The MacBook notch's bottom corner radius, so the resting shape is the notch. */
export const NOTCH_R = 10;
export const EAR = 6;

export function islandLayout(g: Geometry, mode: IslandMode, contentH: number): Size {
  const maxW = WINDOW_W - 2 * EAR - 4;
  const content = Math.min(Math.max(0, Math.ceil(contentH)), WINDOW_H - 48);
  if (g.kind === "notch") {
    const band = g.notch_h;
    const gap = g.notch_w;
    if (mode === "idle") return { w: g.notch_w, h: g.notch_h, r: NOTCH_R, band, gap, ear: 0, visible: true };
    if (mode === "listen") return { w: Math.min(g.notch_w + 2 * WING, maxW), h: band, r: NOTCH_R + 2, band, gap, ear: EAR, visible: true };
    return { w: Math.min(Math.max(CARD_W, g.notch_w + 2 * WING), maxW), h: band + content, r: 20, band, gap, ear: EAR, visible: true };
  }
  // No notch: the same black shape hangs from the menu bar (Mac) or the top edge (Windows).
  const band = g.kind === "menubar" ? Math.max(g.bar_h + 6, 28) : 30;
  // Windows has no camera housing to echo: a plain pill, no top fillets.
  const ear = g.kind === "menubar" ? EAR : 0;
  if (mode === "idle") return { w: 120, h: 0, r: 0, band, gap: 0, ear: 0, visible: false };
  if (mode === "listen") return { w: 156, h: band, r: g.kind === "edge" ? band / 2 : band / 2 - 2, band, gap: 0, ear, visible: true };
  return { w: Math.min(CARD_W, maxW), h: band + content, r: 20, band, gap: 0, ear, visible: true };
}

/** Browser preview and tests: `?geo=notch|menubar|edge&nw=185&nh=32&bar=24`, centred in the viewport. */
export function previewGeometry(q: URLSearchParams, viewportW: number): Geometry {
  const kind = (["notch", "menubar", "edge"].includes(q.get("geo") ?? "") ? q.get("geo") : "notch") as Geometry["kind"];
  const num = (k: string, d: number) => {
    const v = Number(q.get(k));
    return Number.isFinite(v) && v > 0 ? v : d;
  };
  const notch = kind === "notch";
  return {
    kind,
    notch_w: notch ? num("nw", 185) : 0,
    notch_h: notch ? num("nh", 32) : 0,
    bar_h: kind === "edge" ? 0 : num("bar", notch ? 32 : 24),
    center_x: viewportW / 2,
    screen_x: 0,
    screen_y: 0,
    screen_w: viewportW,
    screen_h: 900,
  };
}
