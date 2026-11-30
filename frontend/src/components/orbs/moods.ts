/**
 * Thinking-orb moods and the shared physics. Renderers (three.js metaballs or the SVG goo
 * fallback) only draw the blobs this produces.
 */

export type Mood = "idle" | "calm" | "write" | "retry" | "check" | "query" | "read" | "flow" | "verify";

export interface MoodParams {
  speed: number; // how fast droplets travel their paths
  spread: number; // how far droplets drift from the core
  pulse: number; // swelling amplitude
  spin: number; // cluster rotation speed
  core: number; // core size multiplier
  jitter: number; // nervous noise (retry, verify)
  beat: number; // 0 = smooth breathing, 1 = heartbeat
}

export const MOODS: Record<Mood, MoodParams> = {
  idle: { speed: 0.22, spread: 1.0, pulse: 0.035, spin: 0.015, core: 1.0, jitter: 0, beat: 0 },
  calm: { speed: 0.45, spread: 0.92, pulse: 0.05, spin: 0.04, core: 1.0, jitter: 0, beat: 0 },
  write: { speed: 1.5, spread: 0.62, pulse: 0.05, spin: 0.32, core: 0.96, jitter: 0, beat: 0 },
  retry: { speed: 0.95, spread: 0.85, pulse: 0.07, spin: 0.08, core: 1.0, jitter: 1, beat: 0 },
  check: { speed: 0.2, spread: 0.08, pulse: 0.02, spin: 0.0, core: 1.18, jitter: 0, beat: 0 },
  query: { speed: 0.6, spread: 0.8, pulse: 0.14, spin: 0.05, core: 1.0, jitter: 0, beat: 1 },
  read: { speed: 0.32, spread: 1.38, pulse: 0.04, spin: 0.025, core: 0.94, jitter: 0, beat: 0 },
  flow: { speed: 0.75, spread: 1.0, pulse: 0.05, spin: 0.12, core: 1.0, jitter: 0, beat: 0 },
  verify: { speed: 1.15, spread: 0.7, pulse: 0.09, spin: 0.1, core: 1.0, jitter: 0.35, beat: 0.5 },
};

/** Backend progress steps (SSE `step.phase`) -> mood + caption. */
export function moodForPhase(phase: string | undefined, source?: string): { mood: Mood; caption: string } {
  switch (phase) {
    case "thinking":
      return { mood: "calm", caption: "Thinking" };
    case "reading_schema":
      return { mood: "read", caption: "Reading schema" };
    case "checking":
      return { mood: "check", caption: "Checking query" };
    case "querying":
      return { mood: "query", caption: source ? `Querying ${source}` : "Querying" };
    case "retrying":
      return { mood: "retry", caption: "Fixing query" };
    case "verifying":
      return { mood: "verify", caption: "Verifying results" };
    case "writing":
      return { mood: "write", caption: "Writing answer" };
    case "combining":
      return { mood: "flow", caption: "Combining sources" };
    default:
      return { mood: "calm", caption: "Thinking" };
  }
}

export interface Blob {
  x: number; // units of cluster height, centred on 0
  y: number;
  r: number;
}

const DROPLETS = 6;
// Two out-of-sync sine rhythms per droplet so paths never repeat.
const F1 = [0.73, 0.91, 0.67, 1.07, 0.83, 0.97];
const F2 = [1.31, 1.17, 1.43, 1.21, 1.37, 1.13];
const F3 = [0.41, 0.53, 0.37, 0.47, 0.59, 0.43];
const PH = [0.0, 1.7, 3.1, 4.4, 2.2, 5.3];
const SIZE = [0.062, 0.05, 0.068, 0.046, 0.058, 0.052];

export class OrbPhysics {
  /** Current (gliding) parameters; tween these toward a mood's target. */
  readonly params: MoodParams;
  private t = 0;
  private angle = 0;
  private noise = Array.from({ length: DROPLETS + 1 }, () => ({ x: 0, y: 0 }));

  constructor(mood: Mood = "idle", private random: () => number = Math.random) {
    this.params = { ...MOODS[mood] };
  }

  step(dt: number): Blob[] {
    const p = this.params;
    const d = Math.min(dt, 0.05);
    this.t += d * (0.4 + p.speed * 2.2);
    this.angle += d * p.spin * Math.PI * 2;
    const t = this.t;

    const smooth = Math.sin(t * 1.6) * 0.5 + 0.5;
    const heart = Math.pow(Math.max(0, Math.sin(t * 2.6)), 8);
    const pulse = p.pulse * ((1 - p.beat) * smooth + p.beat * heart);

    for (const n of this.noise) {
      const k = p.jitter * 0.012;
      n.x = n.x * 0.6 + (this.random() - 0.5) * k;
      n.y = n.y * 0.6 + (this.random() - 0.5) * k;
    }

    const blobs: Blob[] = [{ x: this.noise[0]!.x, y: this.noise[0]!.y, r: 0.155 * p.core * (1 + pulse) }];
    for (let i = 0; i < DROPLETS; i++) {
      const theta = (i * Math.PI * 2) / DROPLETS + this.angle + 0.55 * Math.sin(t * F3[i]! + PH[i]!);
      const dist =
        p.spread * (0.25 + 0.085 * Math.sin(t * F1[i]! + PH[i]!) + 0.055 * Math.sin(t * F2[i]! + PH[(i + 2) % 6]!));
      blobs.push({
        x: Math.cos(theta) * dist + this.noise[i + 1]!.x,
        y: Math.sin(theta) * dist + this.noise[i + 1]!.y,
        r: SIZE[i]! * (1 + pulse * 1.6),
      });
    }
    return blobs;
  }
}
