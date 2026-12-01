import "./StatusOrb.css";

export type OrbState = "up" | "degraded" | "down" | "error";

/** 9px health orb, also used for source health. Green = connected, red = failed (the only colours). */
export function StatusOrb({ state, label }: { state: OrbState; label?: string }) {
  return (
    <span className={`status-orb status-orb-${state}`} role="img" aria-label={label ?? `Status: ${state}`}>
      {state === "up" && <span className="status-orb-ripple" aria-hidden="true" />}
    </span>
  );
}

export function sourceOrbState(status: string): OrbState {
  if (status === "connected") return "up";
  if (status === "draft") return "degraded";
  if (status === "error") return "error";
  return "down";
}

export const SOURCE_STATUS_LABEL: Record<string, string> = {
  connected: "Connected",
  draft: "Needs test",
  error: "Error",
  disabled: "Disabled",
};
