/**
 * "Choose data": which tables/collections/projects/operations/tools the AI may use, with descriptions.
 * Nothing is exposed by default. Objects that may modify data (MCP tools without readOnlyHint, REST POST)
 * need an explicit "This doesn't modify data" confirmation before they can be saved as exposed.
 */
import { useMemo, useRef, useState } from "react";

import type { ApiError } from "../lib/api/client";
import type { ExposureIn, Schema, SchemaObject } from "../lib/api/types";
import { annotations, inputSchema, isReadOnlyTool, isTabular, kindTitle, needsConfirmation, operationRequest } from "../lib/engines";
import { integer } from "../lib/format";
import { IconChevron } from "./icons";
import "./DataTree.css";
import { Button, Checkbox, Notice, Tag, TextInput } from "./ui/ui";

interface ObjState {
  exposed: boolean;
  /** Admin ticked "This doesn't modify data" for the current definition. */
  confirm: boolean;
  fingerprint: string | null;
  description: string;
  synonyms: string;
  columns: Record<string, { hidden: boolean; description: string }>;
}

function initState(objects: SchemaObject[]): Record<string, ObjState> {
  const out: Record<string, ObjState> = {};
  for (const o of objects) {
    out[o.path] = {
      exposed: o.exposed,
      confirm: false,
      fingerprint: o.fingerprint ?? null,
      description: o.description ?? "",
      synonyms: o.synonyms.join(", "),
      columns: Object.fromEntries(o.columns.map((c) => [c.name, { hidden: c.hidden, description: c.description ?? "" }])),
    };
  }
  return out;
}

export function toExposure(state: Record<string, ObjState>): ExposureIn {
  return {
    objects: Object.entries(state)
      .filter(([, s]) => s.exposed)
      .map(([path, s]) => ({
        path,
        description: s.description.trim() || null,
        synonyms: s.synonyms
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        columns: Object.entries(s.columns)
          .filter(([, c]) => c.hidden || c.description.trim())
          .map(([name, c]) => ({ name, hidden: c.hidden, description: c.description.trim() || null })),
        confirm: s.confirm,
        // Pin the definition the admin reviewed (backend ignores it if absent).
        ...(s.fingerprint ? { fingerprint: s.fingerprint } : {}),
      })),
  };
}

/** Groups in display order: tabular objects by namespace, then projects, operations, tools. */
function groupObjects(objects: SchemaObject[]): { key: string; title: string; kind: string; objects: SchemaObject[] }[] {
  const map = new Map<string, { key: string; title: string; kind: string; objects: SchemaObject[] }>();
  for (const o of objects) {
    const tabular = isTabular(o);
    const key = tabular ? `t:${o.namespace ?? ""}` : `k:${o.kind}`;
    let g = map.get(key);
    if (!g) {
      const title = tabular ? o.namespace || kindTitle(o.kind) : kindTitle(o.kind, o);
      g = { key, title, kind: tabular ? "tabular" : o.kind, objects: [] };
      map.set(key, g);
    }
    g.objects.push(o);
  }
  const rank = (k: string) => ({ tabular: 0, project: 1, operation: 2, tool: 3 })[k] ?? 4;
  return [...map.values()].sort((a, b) => rank(a.kind) - rank(b.kind));
}

function Verbatim({ label, value }: { label: string; value: unknown }) {
  if (value === null || value === undefined) return null;
  if (typeof value === "object" && !Array.isArray(value) && !Object.keys(value as object).length) return null;
  return (
    <div className="tree-verbatim">
      <div className="micro">{label}</div>
      <pre className="tree-code">{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>
    </div>
  );
}

export function DataTree({
  schema,
  onSave,
  saving,
  saveLabel = "Save",
  error,
}: {
  schema: Schema;
  onSave: (exposure: ExposureIn) => void;
  saving: boolean;
  saveLabel?: string;
  /** Last save error; `objects.<i>.confirm` field errors are shown on the matching row. */
  error?: ApiError;
}) {
  const [state, setState] = useState(() => initState(schema.objects));
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(() => schema.objects.find((o) => o.needs_review)?.path ?? null);
  const savedPaths = useRef<string[]>([]);

  const byPath = useMemo(() => new Map(schema.objects.map((o) => [o.path, o])), [schema.objects]);
  const anyTabular = schema.objects.some(isTabular);
  const allTabular = schema.objects.every(isTabular);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const visible = schema.objects.filter(
      (o) =>
        !q ||
        o.path.toLowerCase().includes(q) ||
        o.name.toLowerCase().includes(q) ||
        o.columns.some((c) => c.name.toLowerCase().includes(q)),
    );
    return groupObjects(visible);
  }, [schema.objects, query]);

  const patch = (path: string, fn: (s: ObjState) => ObjState) => setState((st) => ({ ...st, [path]: fn(st[path]!) }));
  const exposedCount = Object.values(state).filter((s) => s.exposed).length;
  const unconfirmed = Object.entries(state).filter(([path, s]) => {
    const o = byPath.get(path);
    return s.exposed && !!o && needsConfirmation(o) && !s.confirm;
  });
  const reviewCount = schema.objects.filter((o) => o.needs_review).length;
  const diff = schema.diff as { added?: string[]; removed?: string[]; changed?: Record<string, unknown> };

  /** Server-side `objects.<i>.confirm` errors, mapped back to paths. */
  const serverErrors = useMemo(() => {
    const out = new Map<string, string>();
    for (const f of error?.fields ?? []) {
      const loc = f.loc.map(String);
      const at = loc.lastIndexOf("objects");
      const index = at >= 0 ? Number(loc[at + 1]) : NaN;
      const path = savedPaths.current[index];
      if (path) out.set(path, f.message);
    }
    return out;
  }, [error]);

  const save = () => {
    const exposure = toExposure(state);
    savedPaths.current = exposure.objects.map((o) => o.path);
    onSave(exposure);
  };

  const searchLabel = allTabular ? "Search tables and columns" : anyTabular ? "Search" : "Search by name";

  return (
    <div className="tree">
      {reviewCount > 0 && (
        <Notice tone="warning">
          {reviewCount === 1 ? "1 item has" : `${reviewCount} items have`} changed since you enabled {reviewCount === 1 ? "it" : "them"}. Changed
          items are not offered to the AI until you review them and save again.
        </Notice>
      )}
      {schema.stale_exposures.length > 0 && (
        <Notice tone="warning">
          No longer in the source, so not available to the AI: {schema.stale_exposures.join(", ")}
        </Notice>
      )}
      {(diff.added?.length || diff.removed?.length || Object.keys(diff.changed ?? {}).length) ? (
        <Notice>
          Changed since the last sync:{" "}
          {[
            diff.added?.length ? `${diff.added.length} new` : "",
            diff.removed?.length ? `${diff.removed.length} removed` : "",
            Object.keys(diff.changed ?? {}).length ? `${Object.keys(diff.changed ?? {}).length} changed` : "",
          ]
            .filter(Boolean)
            .join(" · ")}
          . New items are not exposed until you select them.
        </Notice>
      ) : null}

      <div className="tree-toolbar">
        <TextInput placeholder={searchLabel} value={query} onChange={(e) => setQuery(e.target.value)} aria-label={searchLabel} />
      </div>

      {groups.map((g) => {
        const all = g.objects.every((o) => state[o.path]?.exposed);
        const some = g.objects.some((o) => state[o.path]?.exposed);
        return (
          <div key={g.key} className="tree-group">
            <div className="tree-group-head">
              {g.kind === "tool" ? (
                // Tools are enabled one by one (PRD §6.4): no select-all.
                <span className="section-title">{g.title}</span>
              ) : (
                <Checkbox
                  checked={all}
                  indeterminate={some && !all}
                  onChange={(v) => g.objects.forEach((o) => patch(o.path, (s) => ({ ...s, exposed: v })))}
                  label={<span className="section-title">{g.title}</span>}
                />
              )}
              {g.kind === "project" && (
                <p className="muted tree-group-hint">The AI can only search the {g.title.toLowerCase()} you select here.</p>
              )}
            </div>
            {g.objects.map((o) => (
              <Row
                key={o.path}
                o={o}
                s={state[o.path]!}
                isOpen={open === o.path}
                onToggleOpen={() => setOpen(open === o.path ? null : o.path)}
                patch={(fn) => patch(o.path, fn)}
                serverError={serverErrors.get(o.path)}
              />
            ))}
          </div>
        );
      })}
      {!groups.length && <div className="muted" style={{ padding: "16px 0" }}>Nothing matches.</div>}

      <div className="tree-footer">
        <span className="muted tabular">
          {exposedCount} of {schema.objects.length} exposed to the AI
          {unconfirmed.length > 0 && ` · confirm or untick ${unconfirmed.length} that may modify data`}
        </span>
        <span className="spacer" />
        <Button variant="primary" busy={saving} disabled={unconfirmed.length > 0} onClick={save}>
          {saveLabel}
        </Button>
      </div>
    </div>
  );
}

function Row({
  o,
  s,
  isOpen,
  onToggleOpen,
  patch,
  serverError,
}: {
  o: SchemaObject;
  s: ObjState;
  isOpen: boolean;
  onToggleOpen: () => void;
  patch: (fn: (s: ObjState) => ObjState) => void;
  serverError?: string;
}) {
  const tabular = isTabular(o);
  const hidden = Object.values(s.columns).filter((c) => c.hidden).length;
  const pii = o.columns.filter((c) => c.pii_suspect).length;
  const op = o.kind === "operation" ? operationRequest(o) : null;
  const mustConfirm = s.exposed && needsConfirmation(o);
  const invalid = typeof (o.details as Record<string, unknown> | undefined)?.invalid === "string" ? String(o.details!.invalid) : null;
  const toolName = o.kind === "tool" ? String((o.details as Record<string, unknown> | undefined)?.tool_name ?? o.path) : null;
  const fieldNoun = o.kind === "collection" ? "fields" : "cols";

  return (
    <div className={`tree-row${s.exposed ? " is-exposed" : ""}${o.needs_review ? " is-review" : ""}`}>
      <div className="tree-row-main">
        <Checkbox
          checked={s.exposed}
          onChange={(v) => {
            patch((x) => ({ ...x, exposed: v, confirm: v ? x.confirm : false }));
            // Show the parameters right away so the admin can judge what they're enabling.
            if (v && needsConfirmation(o) && !isOpen) onToggleOpen();
          }}
          label={<span className="tree-name">{o.name}</span>}
        />
        {op?.method && <Tag strong={op.method !== "GET"}>{op.method}</Tag>}
        {o.kind === "view" && <Tag>View</Tag>}
        {pii > 0 && <Tag>PII?</Tag>}
        {o.needs_review && <Tag strong>Needs review</Tag>}
        {!o.needs_review && o.confirmed && <Tag>Confirmed read-only</Tag>}
        {isReadOnlyTool(o) && <Tag>Read-only</Tag>}
        <span className="spacer" />
        <span className="muted tabular tree-meta">
          {tabular ? (
            <>
              {o.row_estimate !== null && o.row_estimate !== undefined ? `~${integer(o.row_estimate)} rows · ` : ""}
              {o.columns.length} {fieldNoun}
              {hidden ? ` · ${hidden} hidden` : ""}
            </>
          ) : op?.path ? (
            <span className="mono tree-op-path">{op.path}</span>
          ) : toolName && toolName !== o.name ? (
            <span className="mono">{toolName}</span>
          ) : null}
        </span>
        <button type="button" className="text-btn" aria-expanded={isOpen} onClick={onToggleOpen} aria-label={`Details for ${o.path}`}>
          <IconChevron width={12} height={12} style={{ transform: isOpen ? "rotate(180deg)" : undefined }} />
        </button>
      </div>

      {o.needs_review && (
        <div className="tree-inline">
          <span className="muted">
            Changed since you enabled it, so the AI can't use it until you review it and save. Check the details below.
          </span>
        </div>
      )}

      {mustConfirm && !o.requires_confirmation && (
        <div className="tree-inline">
          <div className="tree-confirm" role="group" aria-label={`Review changes to ${o.name}`}>
            <Checkbox checked={s.confirm} onChange={(v) => patch((x) => ({ ...x, confirm: v }))} label={<strong>Changed since approved — I've reviewed it</strong>} />
            {serverError && (
              <div className="field-msg" role="alert">
                {serverError}
              </div>
            )}
          </div>
        </div>
      )}
      {mustConfirm && o.requires_confirmation && (
        <div className="tree-inline">
          <div className="tree-confirm" role="group" aria-label={`Confirm ${o.name} is read-only`}>
            <p>
              {o.kind === "tool"
                ? "This server doesn't mark the tool as read-only. Only enable it if calling it never creates, changes or deletes anything."
                : "POST operations can change data. Only enable this one if it just reads, for example a search."}{" "}
              Check its parameters below.
            </p>
            <Checkbox
              checked={s.confirm}
              onChange={(v) => patch((x) => ({ ...x, confirm: v }))}
              label={<strong>{o.kind === "tool" ? "This tool does not modify data" : "This operation does not modify data"}</strong>}
            />
            {serverError && (
              <div className="field-msg" role="alert">
                {serverError}
              </div>
            )}
          </div>
        </div>
      )}
      {!mustConfirm && serverError && (
        <div className="tree-inline">
          <Notice tone="warning">{serverError}</Notice>
        </div>
      )}

      {isOpen && (
        <div className="tree-detail">
          {o.source_description && (
            // Text from the system itself (untrusted for MCP): plain text only, never markdown/HTML.
            <p className="tree-source-desc">{o.source_description}</p>
          )}
          {invalid && <Notice tone="warning">Can't be used: {invalid}</Notice>}
          <div className="tree-detail-fields">
            <TextInput
              placeholder={tabular ? "Description for the AI, e.g. One row per order, amounts in USD" : "Description for the AI (optional, overrides the one above)"}
              value={s.description}
              onChange={(e) => patch((x) => ({ ...x, description: e.target.value }))}
              aria-label={`Description of ${o.path}`}
            />
            <TextInput
              placeholder="Also called (comma separated), e.g. sales, purchases"
              value={s.synonyms}
              onChange={(e) => patch((x) => ({ ...x, synonyms: e.target.value }))}
              aria-label={`Synonyms for ${o.path}`}
            />
          </div>
          {op && (
            <div className="tree-verbatim">
              <div className="micro">Request</div>
              <pre className="tree-code">
                {op.method ?? "GET"} {op.path ?? ""}
              </pre>
            </div>
          )}
          {!tabular && o.kind !== "project" && <Verbatim label={o.kind === "tool" ? "Input schema" : "Parameters"} value={inputSchema(o)} />}
          {o.kind === "tool" && <Verbatim label="Annotations (as reported by the server)" value={annotations(o)} />}
          {tabular && (
            <div className="tree-cols">
              {o.columns.map((c) => {
                const cs = s.columns[c.name]!;
                return (
                  <div key={c.name} className={`tree-col${cs.hidden ? " is-hidden" : ""}`}>
                    <Checkbox
                      checked={!cs.hidden}
                      onChange={(v) => patch((x) => ({ ...x, columns: { ...x.columns, [c.name]: { ...cs, hidden: !v } } }))}
                      label={<span className="mono tree-col-name">{c.name}</span>}
                    />
                    <span className="mono muted tree-col-type">{c.type}</span>
                    {c.pii_suspect ? <Tag>PII</Tag> : <span aria-hidden="true" />}
                    <TextInput
                      className="tree-col-desc"
                      placeholder="Description"
                      value={cs.description}
                      onChange={(e) => patch((x) => ({ ...x, columns: { ...x.columns, [c.name]: { ...cs, description: e.target.value } } }))}
                      aria-label={`Description of ${c.name}`}
                    />
                  </div>
                );
              })}
              {!o.columns.length && <div className="muted" style={{ fontSize: 12.5 }}>No {o.kind === "collection" ? "fields sampled" : "columns"}.</div>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
