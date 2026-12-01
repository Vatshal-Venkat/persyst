import { describe, expect, it } from "vitest";

import { BLOB_COUNT, MOODS, moodForPhase, OrbPhysics } from "./moods";

describe("OrbPhysics", () => {
  it("produces a two-lobed core plus droplets that move over time", () => {
    const physics = new OrbPhysics("calm", () => 0.5);
    const a = physics.step(0.016);
    let b = a;
    for (let i = 0; i < 30; i++) b = physics.step(0.016);
    expect(a).toHaveLength(BLOB_COUNT);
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

  it("stretches moving droplets along their direction of travel", () => {
    const p = new OrbPhysics("write", () => 0.3);
    let blobs = p.step(0.016);
    for (let i = 0; i < 60; i++) blobs = p.step(0.016);
    const stretched = blobs.filter((b) => (b.s ?? 1) > 1.02);
    expect(stretched.length).toBeGreaterThan(0);
    for (const b of blobs) expect(b.s ?? 1).toBeLessThanOrEqual(1.4 + 1e-9);
  });

  it("gives each orb its own rhythm", () => {
    let seed = 1;
    const rand = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const a = new OrbPhysics("calm", rand).step(0.016);
    const b = new OrbPhysics("calm", rand).step(0.016);
    expect(a[1]!.x).not.toBeCloseTo(b[1]!.x, 3);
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
