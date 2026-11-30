import { ThinkingOrbs } from "./orbs/ThinkingOrbs";
import "./EmptyState.css";
import { Chip } from "./ui/ui";

export function EmptyState({
  name,
  examples,
  hasSources,
  onExample,
}: {
  name?: string;
  examples: string[];
  hasSources: boolean;
  onExample: (q: string) => void;
}) {
  return (
    <div className="empty-state">
      <ThinkingOrbs size="large" mood="idle" />
      <h1 className="page-title empty-title">{name ? `Ask anything, ${name}.` : "Ask anything about your data."}</h1>
      <p className="page-subtitle">
        {hasSources
          ? "Answers come straight from your company's connected sources, with the query and the result table shown."
          : "No data sources are available to you yet. A company admin can connect one in Connect."}
      </p>
      {hasSources && (
        <div className="empty-chips">
          {examples.map((q) => (
            <Chip key={q} onClick={() => onExample(q)}>
              {q}
            </Chip>
          ))}
        </div>
      )}
    </div>
  );
}
