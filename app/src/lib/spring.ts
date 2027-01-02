// A critically damped spring (no overshoot), solved in closed form so any frame time is stable. Retargeting
// keeps the current value and velocity, so an interrupted animation bends toward the new target instead of
// jumping or restarting.

/** Apple's default UI spring: damping 1.0, response ~0.34 s. */
export const RESPONSE_S = 0.34;

export class Spring {
  value: number;
  velocity = 0;
  target: number;
  private readonly omega: number;

  constructor(value: number, response = RESPONSE_S) {
    this.value = value;
    this.target = value;
    this.omega = (2 * Math.PI) / response;
  }

  retarget(target: number): void {
    this.target = target;
  }

  jump(value: number): void {
    this.value = value;
    this.target = value;
    this.velocity = 0;
  }

  /** Advance by dt seconds. Returns true while still moving. */
  step(dt: number): boolean {
    const w = this.omega;
    const x0 = this.value - this.target;
    const a = x0;
    const b = this.velocity + w * x0;
    const e = Math.exp(-w * dt);
    const x = (a + b * dt) * e;
    this.velocity = (b - w * (a + b * dt)) * e;
    this.value = this.target + x;
    if (Math.abs(x) < 0.05 && Math.abs(this.velocity) < 0.5) {
      this.value = this.target;
      this.velocity = 0;
      return false;
    }
    return true;
  }
}
