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
  s?: number; // stretch along the direction of travel (1 = round)
  a?: number; // direction of travel, radians
}

const LOBES = 4; // big overlapping lobes: together one amorphous, slowly reshaping body
const DROPLETS = 2; // small drops that pinch off, drift away and melt back in
/** Renderers size their buffers from this. */
export const BLOB_COUNT = LOBES + DROPLETS;

interface Part {
  fa: number; // angular rhythm
  fd: number; // distance rhythm
  fr: number; // size rhythm
  ph: number;
  ph2: number;
  dir: number; // orbit direction / speed
  base: number;
  size: number;
}

const lerp = (a: number, b: number, k: number) => a + (b - a) * k;

export class OrbPhysics {
  /** Current (gliding) parameters; tween these toward a mood's target. */
  readonly params: MoodParams;
  private t = 0;
  private angle = 0;
  private noise = Array.from({ length: BLOB_COUNT }, () => ({ x: 0, y: 0 }));
  private parts: Part[];
  private prev: { x: number; y: number }[] | null = null;
  private shape = Array.from({ length: BLOB_COUNT }, () => ({ s: 1, a: 0 }));

  constructor(mood: Mood = "idle", private random: () => number = Math.random) {
    this.params = { ...MOODS[mood] };
    const r = () => this.random();
    // Every orb gets its own rhythms, so the shape never repeats and no two orbs match.
    this.parts = Array.from({ length: BLOB_COUNT }, (_, i) => {
      const lobe = i < LOBES;
      return {
        fa: 0.25 + r() * 0.35,
        fd: 0.35 + r() * 0.45,
        fr: 0.3 + r() * 0.4,
        ph: r() * Math.PI * 2,
        ph2: r() * Math.PI * 2,
        dir: (r() < 0.5 ? -1 : 1) * (0.5 + r() * 0.6),
        base: ((i + r() * 0.6) * Math.PI * 2) / (lobe ? LOBES : DROPLETS),
        size: lobe ? 0.085 + r() * 0.04 : 0.04 + r() * 0.022,
      };
    });
  }

  step(dt: number): Blob[] {
    const p = this.params;
    const d = Math.min(dt, 0.05);
    this.t += d * 1.95 * (0.5 + p.speed * 2.4); // 1.95x the original pace
    this.angle += d * p.spin * Math.PI * 2;
    const t = this.t;

    const smooth = Math.sin(t * 1.4) * 0.5 + 0.5;
    const heart = Math.pow(Math.max(0, Math.sin(t * 2.6)), 8);
    const pulse = p.pulse * ((1 - p.beat) * smooth + p.beat * heart);

    for (const n of this.noise) {
      const k = p.jitter * 0.01;
      n.x = n.x * 0.6 + (this.random() - 0.5) * k;
      n.y = n.y * 0.6 + (this.random() - 0.5) * k;
    }

    const blobs: Blob[] = this.parts.map((q, i) => {
      const lobe = i < LOBES;
      const theta = q.base + this.angle + t * q.dir * 0.45 + 0.8 * Math.sin(t * q.fa + q.ph);
      let dist: number;
      let size = q.size * p.core * (1 + pulse) * (1 + 0.18 * Math.sin(t * q.fr + q.ph2));
      if (lobe) {
        // Lobes stay overlapping (one body) but push the outline around.
        dist = Math.min(1, p.spread) * (0.09 + 0.065 * Math.sin(t * q.fd + q.ph2));
      } else {
        // Drops rest inside the body, then now and then pinch off and drift out.
        const away = Math.pow(Math.max(0, Math.sin(t * q.fd * 0.55 + q.ph2)), 2);
        dist = p.spread * (0.08 + 0.26 * away);
        size *= 1 - 0.3 * away;
      }
      return {
        x: Math.cos(theta) * dist + this.noise[i]!.x,
        y: Math.sin(theta) * dist + this.noise[i]!.y,
        r: size,
      };
    });

    // Gentle stretch along the direction of travel: liquid, not rigid.
    if (this.prev && d > 0) {
      blobs.forEach((b, i) => {
        const q = this.prev![i]!;
        const vx = (b.x - q.x) / d;
        const vy = (b.y - q.y) / d;
        const v = Math.hypot(vx, vy);
        const sh = this.shape[i]!;
        sh.s = lerp(sh.s, 1 + Math.min(v * 0.9, 0.4), 0.15);
        if (v > 1e-4) sh.a = Math.atan2(vy, vx);
      });
    }
    this.prev = blobs.map((b) => ({ x: b.x, y: b.y }));
    blobs.forEach((b, i) => {
      b.s = this.shape[i]!.s;
      b.a = this.shape[i]!.a;
    });
    return blobs;
  }
}
