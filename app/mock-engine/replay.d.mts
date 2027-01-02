export function parseSession(text: string): Record<string, object[]>;
export class MockEngine {
  constructor(sessionText: string, opts: { emit: (ev: unknown) => void; speed?: number; engineVersion?: string });
  settings: Record<string, unknown>;
  commands: Array<Record<string, unknown>>;
  listening: boolean;
  connect(): Promise<string>;
  play(section: string, opts?: { from?: string; until?: string; instant?: boolean }): Promise<string>;
  seek(section: string, mark: string): Promise<string>;
  cancel(): void;
  command(cmd: object): void;
}
