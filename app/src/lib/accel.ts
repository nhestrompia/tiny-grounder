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

// Shortcuts the OS or nearly every app already owns. Registering over them either fails or breaks the user's
// muscle memory, so the recorder refuses them up front. Keys are accelerators as accelFromEvent builds them.
const MAC_TAKEN: Record<string, string> = {
  "Super+Space": "Spotlight",
  "Alt+Super+Space": "Finder search",
  "Control+Space": "Input source switching",
  "Control+Alt+Space": "Input source switching",
  "Control+Super+Space": "Emoji & Symbols",
  "Super+Tab": "App Switcher",
  "Shift+Super+Tab": "App Switcher",
  "Super+Backquote": "Switch windows",
  "Super+Q": "Quit",
  "Super+W": "Close window",
  "Super+H": "Hide",
  "Alt+Super+H": "Hide others",
  "Super+M": "Minimize",
  "Super+C": "Copy",
  "Super+V": "Paste",
  "Super+X": "Cut",
  "Super+Z": "Undo",
  "Super+A": "Select all",
  "Super+S": "Save",
  "Super+N": "New",
  "Super+T": "New tab",
  "Super+F": "Find",
  "Super+P": "Print",
  "Super+O": "Open",
  "Super+Comma": "Settings",
  "Shift+Super+3": "Screenshot",
  "Shift+Super+4": "Screenshot",
  "Shift+Super+5": "Screenshot",
  "Control+Shift+Super+3": "Screenshot",
  "Control+Shift+Super+4": "Screenshot",
  "Control+Super+Q": "Lock Screen",
  "Control+Super+F": "Full screen",
  "Alt+Super+D": "Show or hide the Dock",
  "Control+Up": "Mission Control",
  "Control+Down": "App windows",
  "Control+Left": "Switch Space",
  "Control+Right": "Switch Space",
};

const WIN_TAKEN: Record<string, string> = {
  "Alt+Space": "the window menu",
  "Alt+Tab": "the app switcher",
  "Shift+Alt+Tab": "the app switcher",
  "Alt+F4": "closing windows",
  "Control+Alt+Delete": "the security screen",
  "Control+Shift+Escape": "Task Manager",
  "Control+Escape": "the Start menu",
  "Super+Space": "input switching",
  "Super+Tab": "Task View",
  "Super+L": "locking",
  "Super+D": "the desktop",
  "Super+E": "File Explorer",
  "Super+R": "Run",
  "Super+V": "clipboard history",
  "Super+H": "voice typing",
  "Super+Period": "the emoji panel",
  "Shift+Super+S": "screenshots",
  "Control+C": "Copy",
  "Control+V": "Paste",
  "Control+X": "Cut",
  "Control+Z": "Undo",
  "Control+A": "Select all",
  "Control+S": "Save",
  "Control+W": "closing tabs",
  "Control+Space": "input switching",
};

/** Canonical modifier order, so "Alt+Control+K" and "Control+Alt+K" compare equal. */
function canonical(accel: string): string {
  const order = ["Control", "Alt", "Shift", "Super"];
  const alias: Record<string, string> = { Ctrl: "Control", Option: "Alt", Cmd: "Super", Command: "Super", Meta: "Super", Win: "Super" };
  const parts = accel.split("+").map((p) => alias[p] ?? p);
  const key = parts.pop() ?? "";
  const mods = order.filter((m) => parts.includes(m));
  return [...mods, key.length === 1 ? key.toUpperCase() : key].join("+");
}

/** What already uses this shortcut on this OS, or null when it is free as far as we know. */
export function shortcutConflict(accel: string, mac: boolean): string | null {
  return (mac ? MAC_TAKEN : WIN_TAKEN)[canonical(accel)] ?? null;
}

/** One keycap per key: "Alt+Space" → ["⌥", "Space"] on macOS, ["Ctrl", "Alt", "Space"] elsewhere. */
export function accelCaps(accel: string, mac: boolean): string[] {
  const label = accelLabel(accel, mac);
  if (!mac) return label.split("+");
  const caps: string[] = [];
  let rest = label;
  while (rest && "⌃⌥⇧⌘".includes(rest[0])) {
    caps.push(rest[0]);
    rest = rest.slice(1);
  }
  if (rest) caps.push(rest);
  return caps;
}
