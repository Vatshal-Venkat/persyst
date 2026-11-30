import "./StatusOrb.css";

export type OrbState = "up" | "degraded" | "down";

/** 9px health orb. Also used for source health across the app (status is never colour). */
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
  return "down";
}

export const SOURCE_STATUS_LABEL: Record<string, string> = {
  connected: "Connected",
  draft: "Needs test",
  error: "Error",
  disabled: "Disabled",
};
