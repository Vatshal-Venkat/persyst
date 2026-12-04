/** Answer detail panels: query (code), result table, documents, timeline. */
import gsap from "gsap";
import { useEffect, useRef, useState } from "react";

import { chat } from "../../lib/api/endpoints";
import { queryKind } from "../../lib/engines";
import { cellText, integer, seconds } from "../../lib/format";
import { prefersReducedMotion } from "../../lib/theme";
import type { ExecutionView } from "../../routes/chat/state";
import { IconDownload } from "../icons";
import { Chip, CopyPill, Tag } from "../ui/ui";
import "./details.css";

// ---------------------------------------------------------------- code

export function CodePanel({ executions }: { executions: ExecutionView[] }) {
  return (
    <div className="detail-stack">
      {executions.map((e) => (
        <div key={e.id}>
          <div className="detail-head">
            <span className="micro">
              {queryKind(e.query) === "sql" ? "SQL" : "Request"} · {e.sourceName}
            </span>
            {e.status === "rejected" && <Tag strong>Blocked</Tag>}
            {e.status === "error" && <Tag strong>Failed</Tag>}
            <span className="spacer" />
            {e.query && <CopyPill value={e.query} label="Copy" />}
          </div>
          {/* Plain monospace text for every kind (SQL, HTTP request, MCP tools/call, Mongo pipeline): no highlighting. */}
          <pre className="code-box" data-kind={queryKind(e.query)}>
            {e.query || "—"}
          </pre>
          {e.errorMessage && <div className="detail-error">{e.errorMessage}</div>}
        </div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- table

function ResultTable({ execution }: { execution: ExecutionView }) {
  const [rows, setRows] = useState<unknown[][]>(execution.rows);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => setRows(execution.rows), [execution.rows]);
  const more = rows.length < execution.rowCount;

  const loadMore = async (offset: number) => {
    setLoading(true);
    setFailed(false);
    try {
      const page = await chat.rows(execution.id, offset, 200);
      setRows((r) => [...r.slice(0, offset), ...page.rows]);
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  };

  // Conversations reopened from history come without rows: fetch the first page on open.
  const needsFirstPage = execution.rows.length === 0 && execution.rowCount > 0;
  useEffect(() => {
    if (needsFirstPage) void loadMore(0);
  }, [execution.id, needsFirstPage]);

  return (
    <div>
      <div className="detail-head">
        <span className="micro">
          {execution.sourceName} · {integer(execution.rowCount)} {execution.rowCount === 1 ? "row" : "rows"}
          {execution.truncated ? " (limit reached)" : ""}
        </span>
        <span className="spacer" />
        <a className="copy-pill" href={chat.csvUrl(execution.id)} download style={{ borderBottom: "var(--hairline-strong)" }}>
          <IconDownload width={12} height={12} />
          <span>CSV</span>
        </a>
      </div>
      <div className="table-scroll" tabIndex={0} aria-label={`Result from ${execution.sourceName}`}>
        <table className="result-table">
          <thead>
            <tr>
              {execution.columns.map((c, i) => (
                <th key={i} scope="col">
                  {c.name}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, r) => (
              <tr key={r}>
                {row.map((cell, c) => (
                  <td key={c} className={typeof cell === "number" || /^-?\d+(\.\d+)?$/.test(String(cell)) ? "num" : undefined}>
                    {cellText(cell)}
                  </td>
                ))}
              </tr>
            ))}
            {!rows.length && (
              <tr>
                <td colSpan={Math.max(1, execution.columns.length)} className="muted">
                  {loading ? "Loading…" : failed ? "Couldn't load the result." : "No rows."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {more && !(loading && !rows.length) && (
        <div style={{ marginTop: 10 }}>
          <Chip onClick={() => void loadMore(rows.length)} disabled={loading}>
            {loading ? "Loading…" : `Load more (${integer(execution.rowCount - rows.length)} left)`}
          </Chip>
        </div>
      )}
    </div>
  );
}

export function TablePanel({ executions }: { executions: ExecutionView[] }) {
  return (
    <div className="detail-stack">
      {executions.map((e) => (
        <ResultTable key={e.id} execution={e} />
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- documents (REST/MCP sources)

export interface DocumentItem {
  title: string;
  url?: string;
  excerpt?: string;
  mentioned?: boolean;
}

export function DocumentsPanel({ items }: { items: DocumentItem[] }) {
  const sorted = [...items].sort((a, b) => Number(Boolean(b.mentioned)) - Number(Boolean(a.mentioned)));
  return (
    <ul className="doc-list">
      {sorted.map((d, i) => (
        <li key={i}>
          <div className="row">
            <strong>{d.title}</strong>
            {d.url && (
              <a href={d.url} target="_blank" rel="noreferrer noopener" style={{ fontSize: 12.5 }}>
                Open ↗
              </a>
            )}
          </div>
          {d.excerpt && <p className="doc-excerpt">{d.excerpt}</p>}
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------- timeline

export function TimelinePanel({ steps, total }: { steps: { label: string; ms: number }[]; total?: number }) {
  const max = Math.max(1, ...steps.map((s) => s.ms));
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current || prefersReducedMotion()) return;
    const bars = ref.current.querySelectorAll(".timeline-bar > span");
    const tween = gsap.from(bars, { scaleX: 0, transformOrigin: "0% 50%", duration: 0.7, ease: "expo.out", stagger: 0.06 });
    return () => {
      tween.kill();
    };
  }, [steps]);
  return (
    <div className="timeline" ref={ref}>
      {steps.map((s, i) => (
        <div key={i} className="timeline-row">
          <span className="timeline-label">{s.label}</span>
          <span className="timeline-bar" aria-hidden="true">
            <span style={{ width: `${(s.ms / max) * 100}%` }} />
          </span>
          <span className="timeline-ms tabular">{seconds(s.ms)}</span>
        </div>
      ))}
      {total !== undefined && (
        <div className="timeline-row timeline-total">
          <span className="timeline-label">Total</span>
          <span />
          <span className="timeline-ms tabular">{seconds(total)}</span>
        </div>
      )}
    </div>
  );
}
