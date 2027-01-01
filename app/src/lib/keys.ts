// Hotkey gestures. Tap toggles the hands-free session; hold is push-to-talk. Esc twice within 1 s stops the task.

export const HOLD_MS = 350;
export const ESC_WINDOW_MS = 1000;

export type HotkeyAction = { kind: "toggle" } | { kind: "ptt"; down: boolean };

type Timer = ReturnType<typeof setTimeout>;

export class HotkeyGesture {
  private downAt: number | null = null;
  private holdTimer: Timer | null = null;
  private holding = false;
  private readonly emit: (a: HotkeyAction) => void;
  private readonly setTimer: (fn: () => void, ms: number) => Timer;
  private readonly clearTimer: (t: Timer) => void;

  constructor(
    emit: (a: HotkeyAction) => void,
    setTimer: (fn: () => void, ms: number) => Timer = setTimeout,
    clearTimer: (t: Timer) => void = clearTimeout,
  ) {
    this.emit = emit;
    this.setTimer = setTimer;
    this.clearTimer = clearTimer;
  }

  pressed(now: number): void {
    if (this.downAt !== null) return; // key repeat
    this.downAt = now;
    this.holdTimer = this.setTimer(() => {
      this.holding = true;
      this.emit({ kind: "ptt", down: true });
    }, HOLD_MS);
  }

  released(_now: number): void {
    if (this.downAt === null) return;
    if (this.holdTimer) this.clearTimer(this.holdTimer);
    this.holdTimer = null;
    this.downAt = null;
    if (this.holding) {
      this.holding = false;
      this.emit({ kind: "ptt", down: false });
    } else {
      this.emit({ kind: "toggle" });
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
