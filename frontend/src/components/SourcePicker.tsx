import { useState } from "react";

import type { SourceSummary } from "../lib/api/types";
import { IconChevron } from "./icons";
import { StatusOrb, sourceOrbState } from "./StatusOrb";
import { Dropdown, TextInput } from "./ui/ui";

/** "Auto" (default) or pin specific sources for the next question. */
export function SourcePicker({
  sources,
  selected,
  onChange,
}: {
  sources: SourceSummary[];
  selected: string[];
  onChange: (ids: string[]) => void;
}) {
  const [query, setQuery] = useState("");
  const label =
    selected.length === 0
      ? "Auto"
      : selected.length === 1
        ? (sources.find((s) => s.id === selected[0])?.name ?? "1 source")
        : `${selected.length} sources`;
  const filtered = sources.filter((s) => s.name.toLowerCase().includes(query.toLowerCase()));
  const toggle = (id: string) =>
    onChange(selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id]);

  return (
    <Dropdown
      align="center"
      width={300}
      trigger={({ open, toggle: t }) => (
        <button type="button" className="picker-pill" aria-expanded={open} aria-haspopup="listbox" onClick={t}>
          <span>Sources: {label}</span>
          <IconChevron width={12} height={12} />
        </button>
      )}
    >
      {() => (
        <div>
          <div className="section-title" style={{ padding: "0 14px 8px" }}>
            Answer from
          </div>
          {sources.length > 6 && (
            <TextInput
              className="panel-search"
              placeholder="Search sources"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Search sources"
            />
          )}
          <div role="listbox" aria-multiselectable="true" aria-label="Sources">
            <button
              type="button"
              role="option"
              aria-selected={selected.length === 0}
              className={`panel-item${selected.length === 0 ? " is-active" : ""}`}
              onClick={() => onChange([])}
            >
              Auto
              <span className="panel-item-sub">every source you can use</span>
            </button>
            {filtered.map((s) => (
              <button
                key={s.id}
                type="button"
                role="option"
                aria-selected={selected.includes(s.id)}
                className={`panel-item${selected.includes(s.id) ? " is-active" : ""}`}
                onClick={() => toggle(s.id)}
              >
                <StatusOrb state={sourceOrbState(s.status)} />
                {s.name}
                <span className="panel-item-sub">{selected.includes(s.id) ? "selected" : s.preset_id}</span>
              </button>
            ))}
            {!sources.length && (
              <div className="muted" style={{ padding: "6px 14px", fontSize: 12.5 }}>
                No sources connected yet.
              </div>
            )}
          </div>
        </div>
      )}
    </Dropdown>
  );
}
