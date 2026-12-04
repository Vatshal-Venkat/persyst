import { useNavigate } from "react-router";

import { useIsAdmin } from "../lib/auth";
import { IconArrowRight } from "./icons";
import { ThinkingOrbs } from "./orbs/ThinkingOrbs";
import { SOURCE_STATUS_LABEL, StatusOrb, sourceOrbState } from "./StatusOrb";
import "./EmptyState.css";
import { Button } from "./ui/ui";

export function EmptyState({
  name,
  examples,
  hasSources,
  sources = [],
  onExample,
}: {
  name?: string;
  examples: string[];
  hasSources: boolean;
  /** Connected sources the AI can currently answer from, shown as quiet proof it's live. */
  sources?: { id: string; name: string }[];
  onExample: (q: string) => void;
}) {
  const navigate = useNavigate();
  const isAdmin = useIsAdmin();

  return (
    <div className="empty-state">
      <ThinkingOrbs size="large" mood="idle" />
      <h1 className="page-title empty-title">{name ? `Ask anything, ${name}.` : "Ask anything about your data."}</h1>
      <p className="page-subtitle">
        {hasSources
          ? "Answers come from your connected sources, with the query and the result shown."
          : "No data sources are available to you yet. A company admin can connect one in Connect."}
      </p>

      {sources.length > 0 && (
        <ul className="empty-sources" aria-label="Sources this can answer from">
          <li className="micro empty-sources-label">Answering from</li>
          {sources.map((s) => (
            <li key={s.id} className="empty-source">
              <StatusOrb state={sourceOrbState("connected")} label={SOURCE_STATUS_LABEL.connected} />
              {s.name}
            </li>
          ))}
        </ul>
      )}

      {hasSources ? (
        <div className="empty-examples">
          {examples.map((q, i) => (
            <button key={q} type="button" className="empty-example" onClick={() => onExample(q)}>
              <span className="empty-example-num tabular" aria-hidden="true">
                {String(i + 1).padStart(2, "0")}
              </span>
              <span className="empty-example-text">{q}</span>
              <IconArrowRight className="empty-example-arrow" />
            </button>
          ))}
        </div>
      ) : (
        isAdmin && (
          <Button variant="primary" className="empty-cta" onClick={() => navigate("/connect/new")}>
            Connect a source
          </Button>
        )
      )}
    </div>
  );
}
