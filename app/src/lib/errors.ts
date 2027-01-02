/** Plain, bounded text for a failed native action. Callers still escape it before putting it in HTML. */
export function errorText(e: unknown): string {
  let raw = "";
  if (typeof e === "string") raw = e;
  else if (e instanceof Error) raw = e.message;
  else if (e && typeof e === "object" && "message" in e) raw = String((e as { message?: unknown }).message ?? "");
  else if (e != null) raw = String(e);
  raw = raw.replace(/\s+/g, " ").trim();
  if (!raw) raw = "Something went wrong.";
  return raw.length > 240 ? `${raw.slice(0, 239)}…` : raw;
}
