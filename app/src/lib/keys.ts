// Hotkey gestures. Press to toggle the hands-free session, or hold to talk (the user picks in Settings). Esc
// twice within 1 s stops the task.

export const ESC_WINDOW_MS = 1000;

export type HotkeyMode = "toggle" | "hold";
export type HotkeyAction = { kind: "toggle" } | { kind: "ptt"; down: boolean };

/**
 * Turns raw hotkey presses into actions. Toggle acts on key-down (no waiting for the release), hold maps down
 * and up to push-to-talk. OS key repeat and stray releases are ignored.
 */
export class HotkeyGesture {
  private down = false;
  private holding = false;
  private readonly emit: (a: HotkeyAction) => void;
  private readonly mode: () => HotkeyMode;

  constructor(emit: (a: HotkeyAction) => void, mode: () => HotkeyMode) {
    this.emit = emit;
    this.mode = mode;
  }

  pressed(): void {
    if (this.down) return; // key repeat
    this.down = true;
    if (this.mode() === "hold") {
      this.holding = true;
      this.emit({ kind: "ptt", down: true });
    } else {
      this.emit({ kind: "toggle" });
    }
  }

  released(): void {
    if (!this.down) return;
    this.down = false;
    if (this.holding) {
      this.holding = false;
      this.emit({ kind: "ptt", down: false });
    }
  }
}

export class DoubleEsc {
  private last = -Infinity;
  /** Returns true on the second Esc inside the window. */
  press(now: number): boolean {
    if (now - this.last <= ESC_WINDOW_MS) {
      this.last = -Infinity;
      return true;
    }
    this.last = now;
    return false;
  }
}
