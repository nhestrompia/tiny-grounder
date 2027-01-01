// Hotkey strings in the Tauri global-shortcut accelerator format ("Alt+Space", "Control+Alt+Space").

export interface KeyLike {
  key: string;
  code: string;
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}

const MODIFIER_CODES = new Set([
  "AltLeft",
  "AltRight",
  "ControlLeft",
  "ControlRight",
  "MetaLeft",
  "MetaRight",
  "ShiftLeft",
  "ShiftRight",
]);

/** The key part of an accelerator from KeyboardEvent.code, or null for keys we don't accept. */
function keyPart(code: string): string | null {
  if (/^Key[A-Z]$/.test(code)) return code.slice(3);
  if (/^Digit[0-9]$/.test(code)) return code.slice(5);
  if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) return code;
  const named: Record<string, string> = {
    Space: "Space",
    Enter: "Enter",
    Backquote: "Backquote",
    Slash: "Slash",
    Backslash: "Backslash",
    Period: "Period",
    Comma: "Comma",
    Semicolon: "Semicolon",
    Quote: "Quote",
    BracketLeft: "BracketLeft",
    BracketRight: "BracketRight",
    Minus: "Minus",
    Equal: "Equal",
  };
  return named[code] ?? null;
}

/**
 * Build an accelerator from a key event. Needs at least one of Ctrl/Alt/Cmd so a global hotkey never eats
 * plain typing. Returns null while only modifiers are down or for unsupported keys.
 */
export function accelFromEvent(e: KeyLike): string | null {
  if (MODIFIER_CODES.has(e.code)) return null;
  const key = keyPart(e.code);
  if (!key) return null;
  if (!e.ctrlKey && !e.altKey && !e.metaKey) return null;
  const mods: string[] = [];
  if (e.ctrlKey) mods.push("Control");
  if (e.altKey) mods.push("Alt");
  if (e.shiftKey) mods.push("Shift");
  if (e.metaKey) mods.push("Super");
  return [...mods, key].join("+");
}

/** Human form: ⌃⌥Space on macOS, Ctrl+Alt+Space elsewhere. */
export function accelLabel(accel: string, mac: boolean): string {
  const parts = accel.split("+");
  const key = parts.pop() ?? "";
  if (mac) {
    const sym: Record<string, string> = {
      Control: "⌃",
      Ctrl: "⌃",
      Alt: "⌥",
      Option: "⌥",
      Shift: "⇧",
      Super: "⌘",
      Cmd: "⌘",
      Command: "⌘",
      CommandOrControl: "⌘",
    };
    return parts.map((p) => sym[p] ?? p).join("") + key;
  }
  const word: Record<string, string> = { Control: "Ctrl", Super: "Win", CommandOrControl: "Ctrl", Option: "Alt" };
  return [...parts.map((p) => word[p] ?? p), key].join("+");
}
