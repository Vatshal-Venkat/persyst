import { useEffect, useState } from "react";

import { health } from "../lib/api/endpoints";
import type { OrbState } from "./StatusOrb";

/** Polls /readyz. Slow (>2.5s) = degraded, failing = down. */
export function useHealth(intervalMs = 30_000): OrbState {
  const [state, setState] = useState<OrbState>("up");
  useEffect(() => {
    let alive = true;
    const check = async () => {
      const started = performance.now();
      try {
        const res = await health.ready();
        if (!alive) return;
        const slow = performance.now() - started > 2500;
        setState(res.status === "up" && !slow ? "up" : "degraded");
      } catch {
        if (alive) setState("down");
      }
    };
    void check();
    const id = window.setInterval(check, intervalMs);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [intervalMs]);
  return state;
}
