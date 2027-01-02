const MAP: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

/** Escape engine text before it goes into innerHTML. Transcripts are user speech; never trust them as markup. */
export function esc(v: unknown): string {
  return String(v ?? "").replace(/[&<>"']/g, (c) => MAP[c]);
}
