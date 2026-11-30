import { describe, expect, it } from "vitest";

import { MOODS, moodForPhase, OrbPhysics } from "./moods";

describe("OrbPhysics", () => {
  it("produces a core plus six droplets that move over time", () => {
    const physics = new OrbPhysics("calm", () => 0.5);
    const a = physics.step(0.016);
    let b = a;
    for (let i = 0; i < 30; i++) b = physics.step(0.016);
    expect(a).toHaveLength(7);
    expect(b[1]!.x).not.toBeCloseTo(a[1]!.x, 5);
  });

  it("'check' pulls droplets into the core", () => {
    const spread = (mood: keyof typeof MOODS) => {
      const p = new OrbPhysics(mood, () => 0.5);
      const blobs = p.step(0.016);
      return Math.max(...blobs.slice(1).map((b) => Math.hypot(b.x, b.y)));
    };
    expect(spread("check")).toBeLessThan(spread("read") / 5);
  });

  it("is stable with huge frame gaps (tab was in background)", () => {
    const p = new OrbPhysics("write", () => 0.5);
    const blobs = p.step(10);
    for (const b of blobs) {
      expect(Number.isFinite(b.x) && Number.isFinite(b.y) && b.r > 0).toBe(true);
      expect(Math.abs(b.x)).toBeLessThan(0.6);
    }
  });
});

describe("moodForPhase", () => {
  it("maps every backend phase", () => {
    expect(moodForPhase("querying", "Sales DB")).toEqual({ mood: "query", caption: "Querying Sales DB" });
    expect(moodForPhase("checking").mood).toBe("check");
    expect(moodForPhase("reading_schema").mood).toBe("read");
    expect(moodForPhase("verifying").mood).toBe("verify");
    expect(moodForPhase("combining").mood).toBe("flow");
    expect(moodForPhase(undefined).mood).toBe("calm");
  });
});
