/** "Choose data": which tables/columns the AI may use, with descriptions. Nothing is exposed by default. */
import { useMemo, useState } from "react";

import type { ExposureIn, Schema, SchemaObject } from "../lib/api/types";
import { integer } from "../lib/format";
import { IconChevron } from "./icons";
import "./DataTree.css";
import { Button, Checkbox, Notice, Tag, TextInput } from "./ui/ui";

interface ObjState {
  exposed: boolean;
  description: string;
  synonyms: string;
  columns: Record<string, { hidden: boolean; description: string }>;
}

function initState(objects: SchemaObject[]): Record<string, ObjState> {
  const out: Record<string, ObjState> = {};
  for (const o of objects) {
    out[o.path] = {
      exposed: o.exposed,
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
      })),
  };
}

export function DataTree({
  schema,
  onSave,
  saving,
  saveLabel = "Save",
}: {
  schema: Schema;
  onSave: (exposure: ExposureIn) => void;
  saving: boolean;
  saveLabel?: string;
}) {
  const [state, setState] = useState(() => initState(schema.objects));
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(null);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const map = new Map<string, SchemaObject[]>();
    for (const o of schema.objects) {
      if (q && !o.path.toLowerCase().includes(q) && !o.columns.some((c) => c.name.toLowerCase().includes(q))) continue;
      const ns = o.namespace ?? "";
      map.set(ns, [...(map.get(ns) ?? []), o]);
    }
    return [...map.entries()];
  }, [schema.objects, query]);

  const patch = (path: string, fn: (s: ObjState) => ObjState) => setState((st) => ({ ...st, [path]: fn(st[path]!) }));
  const exposedCount = Object.values(state).filter((s) => s.exposed).length;
  const diff = schema.diff as { added?: string[]; removed?: string[]; changed?: Record<string, unknown> };

  return (
    <div className="tree">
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
            Object.keys(diff.changed ?? {}).length ? `${Object.keys(diff.changed ?? {}).length} with column changes` : "",
          ]
            .filter(Boolean)
            .join(" · ")}
          . New tables are not exposed until you select them.
        </Notice>
      ) : null}

      <div className="tree-toolbar">
        <TextInput placeholder="Search tables and columns" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Search tables and columns" />
      </div>

      {groups.map(([ns, objects]) => {
        const all = objects.every((o) => state[o.path]?.exposed);
        const some = objects.some((o) => state[o.path]?.exposed);
        return (
          <div key={ns} className="tree-group">
            <div className="tree-group-head">
              <Checkbox
                checked={all}
                indeterminate={some && !all}
                onChange={(v) => objects.forEach((o) => patch(o.path, (s) => ({ ...s, exposed: v })))}
                label={<span className="section-title">{ns || "Tables"}</span>}
              />
            </div>
            {objects.map((o) => {
              const s = state[o.path]!;
              const isOpen = open === o.path;
              const hidden = Object.values(s.columns).filter((c) => c.hidden).length;
              const pii = o.columns.filter((c) => c.pii_suspect).length;
              return (
                <div key={o.path} className={`tree-row${s.exposed ? " is-exposed" : ""}`}>
                  <div className="tree-row-main">
                    <Checkbox checked={s.exposed} onChange={(v) => patch(o.path, (x) => ({ ...x, exposed: v }))} label={<span className="tree-name">{o.name}</span>} />
                    {o.kind === "view" && <Tag>View</Tag>}
                    {pii > 0 && <Tag>PII?</Tag>}
                    <span className="spacer" />
                    <span className="muted tabular tree-meta">
                      {o.row_estimate !== null && o.row_estimate !== undefined ? `~${integer(o.row_estimate)} rows · ` : ""}
                      {o.columns.length} cols{hidden ? ` · ${hidden} hidden` : ""}
                    </span>
                    <button type="button" className="text-btn" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : o.path)} aria-label={`Details for ${o.path}`}>
                      <IconChevron width={12} height={12} style={{ transform: isOpen ? "rotate(180deg)" : undefined }} />
                    </button>
                  </div>
                  {isOpen && (
                    <div className="tree-detail">
                      <div className="tree-detail-fields">
                        <TextInput
                          placeholder="Description for the AI, e.g. One row per order, amounts in USD"
                          value={s.description}
                          onChange={(e) => patch(o.path, (x) => ({ ...x, description: e.target.value }))}
                          aria-label={`Description of ${o.path}`}
                        />
                        <TextInput
                          placeholder="Also called (comma separated), e.g. sales, purchases"
                          value={s.synonyms}
                          onChange={(e) => patch(o.path, (x) => ({ ...x, synonyms: e.target.value }))}
                          aria-label={`Synonyms for ${o.path}`}
                        />
                      </div>
                      <div className="tree-cols">
                        {o.columns.map((c) => {
                          const cs = s.columns[c.name]!;
                          return (
                            <div key={c.name} className={`tree-col${cs.hidden ? " is-hidden" : ""}`}>
                              <Checkbox
                                checked={!cs.hidden}
                                onChange={(v) =>
                                  patch(o.path, (x) => ({ ...x, columns: { ...x.columns, [c.name]: { ...cs, hidden: !v } } }))
                                }
                                label={<span className="mono tree-col-name">{c.name}</span>}
                              />
                              <span className="mono muted tree-col-type">{c.type}</span>
                              {c.pii_suspect ? <Tag>PII</Tag> : <span aria-hidden="true" />}
                              <TextInput
                                className="tree-col-desc"
                                placeholder="Description"
                                value={cs.description}
                                onChange={(e) =>
                                  patch(o.path, (x) => ({ ...x, columns: { ...x.columns, [c.name]: { ...cs, description: e.target.value } } }))
                                }
                                aria-label={`Description of ${c.name}`}
                              />
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        );
      })}
      {!groups.length && <div className="muted" style={{ padding: "16px 0" }}>Nothing matches.</div>}

      <div className="tree-footer">
        <span className="muted tabular">
          {exposedCount} of {schema.objects.length} exposed to the AI
        </span>
        <span className="spacer" />
        <Button variant="primary" busy={saving} onClick={() => onSave(toExposure(state))}>
          {saveLabel}
        </Button>
      </div>
    </div>
  );
}
