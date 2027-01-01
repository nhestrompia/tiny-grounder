// Mock engine core: replays a recorded session (JSONL) in protocol v1 and reacts to app commands.
// Used by the Node WebSocket mock (server.mjs), the unit tests, and the app's in-page --mock-engine mode.
//
// Session file format, one JSON object per line:
//   {"section": "boot"}                 start a named section (boot | task | error | ...)
//   {"t": 120, "ev": {...}}             wait t ms (scaled by speed), then emit ev
//   {"levels": {"ms": 900, "shape": "speech" | "room"}}   emit level events at 20 Hz for ms
//   {"wait": "answer"}                  pause until the app sends answer{}
//   {"mark": "ask"}                     a named point, used by seek() for screenshots and tests
// Lines starting with // are comments.

export function parseSession(text) {
  const sections = {};
  let cur = null;
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("//")) continue;
    const obj = JSON.parse(line);
    if (obj.section) {
      cur = sections[obj.section] = [];
      continue;
    }
    if (!cur) throw new Error("session line before any section");
    cur.push(obj);
  }
  return sections;
}

// Deterministic PRNG so screenshots are stable.
function rng(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

function levelSeries(ms, shape, rand) {
  const n = Math.max(1, Math.round(ms / 50));
  const out = [];
  for (let i = 0; i < n; i++) {
    if (shape === "speech") {
      const syllable = Math.abs(Math.sin(i * 0.9)) * 0.55;
      out.push(Math.min(1, 0.08 + syllable + rand() * 0.3));
    } else {
      out.push(0.02 + rand() * 0.05);
    }
  }
  return out;
}

export class MockEngine {
  /**
   * @param {string} sessionText JSONL
   * @param {{emit: (ev: object) => void, speed?: number, engineVersion?: string}} opts
   */
  constructor(sessionText, opts) {
    this.sections = parseSession(sessionText);
    this.emit = opts.emit;
    this.speed = opts.speed ?? 1;
    this.engineVersion = opts.engineVersion ?? "mock-0.1";
    this.run = 0; // bumps to cancel the running section
    this.waiting = null;
    this.listening = false;
    // Engine settings as the real engine keeps them (docs/voice-engine-protocol.md → Settings).
    this.settings = { target: "local", mic_device: null, voice_replies: false, learn: true };
    this.options = {
      target: ["local", "mac-vm", "win-vm"],
      mic_device: [
        { index: 0, name: "MacBook Pro Microphone", default: true },
        { index: 1, name: "USB Headset", default: false },
      ],
      voice_replies: [true, false],
      learn: [true, false],
    };
    this.commands = [];
    this.rand = rng(7);
  }

  /** Send hello and run the boot section. */
  connect() {
    this.emit({ type: "hello", protocol: 1, engine_version: this.engineVersion, settings: { ...this.settings }, model: "e4b" });
    return this.play("boot");
  }

  async play(section, { from, until, instant = false } = {}) {
    const lines = this.sections[section];
    if (!lines) return "missing";
    const myRun = ++this.run;
    let started = from === undefined;
    for (const line of lines) {
      if (myRun !== this.run) return "cancelled";
      if (line.mark !== undefined) {
        if (!started && line.mark === from) started = true;
        if (until !== undefined && line.mark === until) return "marked";
        continue;
      }
      if (!started) continue;
      if (line.wait) {
        if (instant) continue; // seeking runs through asks as if answered
        const reply = await new Promise((resolve) => (this.waiting = { kind: line.wait, resolve }));
        this.waiting = null;
        if (myRun !== this.run || reply === null) return "cancelled";
        continue;
      }
      if (line.levels) {
        const series = levelSeries(line.levels.ms, line.levels.shape, this.rand);
        for (const rms of series) {
          if (myRun !== this.run) return "cancelled";
          if (!instant) await this.sleep(50);
          this.emit({ type: "level", rms: Math.round(rms * 1000) / 1000 });
        }
        continue;
      }
      if (line.t && !instant) await this.sleep(line.t);
      if (myRun !== this.run) return "cancelled";
      if (line.ev) this.emit(line.ev);
    }
    return "ended";
  }

  /** Jump straight to a named mark (no delays) and freeze there. For screenshots and tests. */
  seek(section, mark) {
    this.emit({ type: "hello", protocol: 1, engine_version: this.engineVersion, settings: { ...this.settings }, model: "e4b" });
    if (section !== "boot") {
      // Boot state first so setup items and idle are in place.
      void this.play("boot", { instant: true });
    }
    return this.play(section, { until: mark, instant: true });
  }

  sleep(ms) {
    return new Promise((r) => setTimeout(r, ms / this.speed));
  }

  cancel() {
    this.run++;
    if (this.waiting) this.waiting.resolve(null);
  }

  /** Handle one app → engine command (already parsed JSON). */
  command(cmd) {
    this.commands.push(cmd);
    switch (cmd.type) {
      case "listen":
        this.cancel();
        this.listening = !!cmd.on;
        if (cmd.on) void this.play("task");
        else this.emit({ type: "state", phase: "idle" });
        return;
      case "ptt":
        if (cmd.down) {
          this.cancel();
          void this.play("task");
        }
        return;
      case "text":
        this.cancel();
        if (/fail|error/i.test(cmd.request)) void this.play("error");
        else {
          this.emit({ type: "turn", text: cmd.request });
          void this.play("task", { from: "turn" });
        }
        return;
      case "answer":
        if (this.waiting && this.waiting.kind === "answer") this.waiting.resolve(cmd);
        return;
      case "stop":
        this.cancel();
        this.emit({ type: "done", summary: "Stopped.", verified: false });
        this.emit({ type: "state", phase: this.listening ? "listening" : "idle" });
        return;
      case "undo":
        this.emit({ type: "done", summary: "Undid the last step.", verified: true });
        return;
      case "settings":
        if (cmd.set && typeof cmd.set === "object") Object.assign(this.settings, cmd.set);
        this.emit({ type: "settings", values: { ...this.settings }, options: this.options });
        return;
      case "shutdown":
        this.cancel();
        this.emit({ type: "state", phase: "idle", detail: "shutting down" });
        return;
    }
  }
}
