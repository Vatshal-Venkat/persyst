import type { TestReport } from "../lib/api/types";
import { PENDING_STAGES } from "../lib/engines";
import "./TestChecklist.css";

const WORD: Record<string, string> = { passed: "Passed", warning: "Warning", failed: "Failed", skipped: "Skipped" };

/** Staged connection test: orb fill states + words, never colour. */
export function TestChecklist({ report, running, engine = "sql" }: { report?: TestReport | null; running: boolean; engine?: string }) {
  const pending = PENDING_STAGES[engine] ?? PENDING_STAGES.sql!;
  const stages = running || !report ? pending.map((s) => ({ ...s, status: "running", detail: null })) : report.stages;
  return (
    <ul className={`checklist${running ? " is-running" : ""}`} aria-live="polite">
      {stages.map((s) => (
        <li key={s.key} className={`checklist-row checklist-${s.status}`}>
          <span className="checklist-orb" aria-hidden="true" />
          <span className="checklist-label">{s.label}</span>
          <span className="checklist-status micro">{s.status === "running" ? "Checking" : (WORD[s.status] ?? s.status)}</span>
          {s.detail && <span className="checklist-detail">{s.detail}</span>}
        </li>
      ))}
    </ul>
  );
}
