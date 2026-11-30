import type { TestReport } from "../lib/api/types";
import "./TestChecklist.css";

const PENDING = [
  { key: "network", label: "Host reachable" },
  { key: "tls", label: "Encrypted connection" },
  { key: "auth", label: "Signed in" },
  { key: "privileges", label: "Read-only access" },
  { key: "metadata", label: "Tables visible" },
];

const WORD: Record<string, string> = { passed: "Passed", warning: "Warning", failed: "Failed", skipped: "Skipped" };

/** Staged connection test: orb fill states + words, never colour. */
export function TestChecklist({ report, running }: { report?: TestReport | null; running: boolean }) {
  const stages = running || !report ? PENDING.map((s) => ({ ...s, status: "running", detail: null })) : report.stages;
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
