import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";

import { Hairline } from "../../components/Hairline";
import { SOURCE_STATUS_LABEL, StatusOrb, sourceOrbState } from "../../components/StatusOrb";
import { Button, Chip, Empty, ErrorNote, Loading, Segmented, Tag, TextInput } from "../../components/ui/ui";
import { catalog as catalogApi, requests as requestsApi, sources as sourcesApi } from "../../lib/api/endpoints";
import type { CatalogEntry } from "../../lib/api/types";
import { useResource } from "../../lib/useResource";
import { RequestModal } from "./RequestModal";

// ---------------------------------------------------------------- list

// A few common presets offered as one-click shortcuts when there's nothing connected yet,
// instead of sending every new tenant through the full catalog for their first source.
const QUICK_START_IDS = ["postgres", "mysql", "jira", "github"];

export function ConnectorsPage() {
  const navigate = useNavigate();
  const list = useResource(() => sourcesApi.list(), []);
  const cat = useResource(() => catalogApi.get(), []);
  const presetName = (id: string) => cat.data?.entries.find((e) => e.id === id)?.name ?? id;

  const counts = useMemo(() => {
    const data = list.data ?? [];
    return {
      connected: data.filter((s) => s.status === "connected").length,
      attention: data.filter((s) => s.status === "error" || s.status === "draft").length,
      total: data.length,
    };
  }, [list.data]);

  const quickStart = useMemo(() => {
    const entries = cat.data?.entries ?? [];
    return QUICK_START_IDS.map((id) => entries.find((e) => e.id === id)).filter(
      (e): e is CatalogEntry => !!e && e.status === "available",
    );
  }, [cat.data]);

  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Workspace · Sources</span>
          <h1 className="page-title">Connectors</h1>
          <p className="page-subtitle">Sources Persyst can answer from. Nothing is visible to the AI until you choose it.</p>
        </div>
        <Button variant="primary" onClick={() => navigate("/connect/new")}>
          Add connector
        </Button>
      </div>

      {counts.total > 0 && (
        <div className="stat-grid" aria-label="Connector status">
          <div className="stat-cell">
            <span className="stat-num tabular">{counts.connected}</span>{" "}
            <span className="stat-label">
              <StatusOrb state="up" />
              connected
            </span>
          </div>
          <div className="stat-cell">
            <span className="stat-num tabular">{counts.attention}</span>{" "}
            <span className="stat-label">
              {counts.attention > 0 && <StatusOrb state="error" />}
              need{counts.attention === 1 ? "s" : ""} attention
            </span>
          </div>
          <div className="stat-cell">
            <span className="stat-num tabular">{counts.total}</span> <span className="stat-label">total</span>
          </div>
        </div>
      )}

      {!!list.data?.length && (
        <div className="list-head" aria-hidden="true">
          <span />
          <span>Name</span>
          <span className="hide-sm">Type</span>
          <span className="hide-sm">Description</span>
          <span>Status</span>
        </div>
      )}

      {list.loading && !list.data && <Loading />}
      <ErrorNote error={list.error} />
      {list.data?.length === 0 && (
        <div className="connectors-empty">
          <Empty title="No connectors yet">
            Connect a database, a tool like Jira or GitHub, an API or a spreadsheet to start asking questions.
          </Empty>
          {quickStart.length > 0 && (
            <div className="connectors-quickstart">
              <span className="section-title">Quick start</span>
              <div className="row-wrap">
                {quickStart.map((e) => (
                  <Chip key={e.id} onClick={() => navigate(`/connect/new/${e.id}`)}>
                    {e.name}
                  </Chip>
                ))}
                <Link to="/connect/new" className="link-btn">
                  Browse the full catalog
                </Link>
              </div>
            </div>
          )}
        </div>
      )}
      {list.data?.map((s) => (
        <Link key={s.id} to={`/connect/sources/${s.id}`} className="list-row">
          <StatusOrb state={sourceOrbState(s.status)} label={SOURCE_STATUS_LABEL[s.status]} />
          <span className="list-row-name">
            <span className="catalog-mark catalog-mark-sm" aria-hidden="true">
              {initials(presetName(s.preset_id))}
            </span>
            {s.name}
          </span>
          <span className="muted hide-sm">{presetName(s.preset_id)}</span>
          <span className="muted hide-sm">{s.description ?? ""}</span>
          <span className={`micro status-word status-word-${s.status}`}>{SOURCE_STATUS_LABEL[s.status] ?? s.status}</span>
        </Link>
      ))}
    </>
  );
}

// ---------------------------------------------------------------- catalog

const CATEGORIES = [
  { value: "all", label: "All" },
  { value: "databases", label: "Databases" },
  { value: "warehouses", label: "Warehouses" },
  { value: "saas", label: "SaaS tools" },
  { value: "files", label: "Files" },
] as const;

function initials(name: string): string {
  const words = name.replace(/[^A-Za-z0-9 ]/g, " ").split(/\s+/).filter(Boolean);
  return (words.length > 1 ? (words[0]![0] ?? "") + (words[1]![0] ?? "") : name.slice(0, 2)).toUpperCase();
}

function Tile({ entry, onPick }: { entry: CatalogEntry; onPick: (e: CatalogEntry) => void }) {
  const soon = entry.status === "coming_soon";
  return (
    <button type="button" className={`catalog-tile${soon ? " is-soon" : ""}`} onClick={() => onPick(entry)}>
      <span className="catalog-mark" aria-hidden="true">
        {initials(entry.name)}
      </span>
      <span className="catalog-name">{entry.name}</span>
      {entry.description && <span className="catalog-desc">{entry.description}</span>}
      {soon && <Tag>Soon · Request</Tag>}
      {entry.status === "beta" && <Tag>Beta</Tag>}
    </button>
  );
}

export function CatalogPage() {
  const navigate = useNavigate();
  const cat = useResource(() => catalogApi.get(), []);
  const [category, setCategory] = useState<(typeof CATEGORIES)[number]["value"]>("all");
  const [query, setQuery] = useState("");
  const [requestFor, setRequestFor] = useState<string | null>(null);

  const entries = cat.data?.entries ?? [];
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return entries.filter(
      (e) =>
        e.category !== "custom" &&
        (category === "all" || e.category === category) &&
        (!q || e.name.toLowerCase().includes(q) || e.keywords.some((k) => k.toLowerCase().includes(q))),
    );
  }, [entries, category, query]);
  const custom = entries.filter((e) => e.category === "custom");

  const pick = (e: CatalogEntry) => {
    if (e.status === "coming_soon") setRequestFor(e.name);
    else navigate(`/connect/new/${e.id}`);
  };

  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Connectors · Catalog</span>
          <h1 className="page-title">Add a connector</h1>
          <p className="page-subtitle">Pick your tool. If it isn't here, build your own or ask us to add it.</p>
        </div>
      </div>
      <div className="catalog-tools">
        <TextInput placeholder="Search tools…" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Search tools" autoFocus />
        <Segmented id="catalog-cat" label="Category" value={category} onChange={setCategory} options={[...CATEGORIES]} />
      </div>
      {cat.loading && !cat.data && <Loading />}
      <ErrorNote error={cat.error} />
      {filtered.length > 0 && (
        <div className="catalog-grid">
          {filtered.map((e) => (
            <Tile key={e.id} entry={e} onPick={pick} />
          ))}
        </div>
      )}
      {cat.data && !filtered.length && (
        <Empty title={`No match for “${query}”`}>Build it yourself below, or request it and we'll add it.</Empty>
      )}

      <div className="catalog-section-title section-title">Build your own</div>
      <Hairline />
      <div className="catalog-grid" style={{ borderTop: 0 }}>
        {custom.map((e) => (
          <Tile key={e.id} entry={e} onPick={pick} />
        ))}
      </div>

      <div className="catalog-section-title section-title">Can't find your tool?</div>
      <Hairline />
      <div className="row-wrap" style={{ padding: "18px 0" }}>
        <span className="muted" style={{ fontSize: 14 }}>
          Tell us what you use. Our team is notified right away, and you'll hear back when it's available.
        </span>
        <span className="spacer" />
        <Button variant="primary" onClick={() => setRequestFor(query)}>
          Request a connector
        </Button>
      </div>

      <RequestModal open={requestFor !== null} initialName={requestFor ?? ""} onClose={() => setRequestFor(null)} />
    </>
  );
}

// ---------------------------------------------------------------- requests

const STATUS_WORD: Record<string, string> = {
  requested: "Requested",
  planned: "Planned",
  in_progress: "In progress",
  available: "Available",
  declined: "Declined",
};

export function RequestsPage() {
  const list = useResource(() => requestsApi.list(), []);
  const [open, setOpen] = useState(false);
  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Workspace · Requests</span>
          <h1 className="page-title">Requests</h1>
          <p className="page-subtitle">Connectors you've asked us to add.</p>
        </div>
        <Button variant="primary" onClick={() => setOpen(true)}>
          Request a connector
        </Button>
      </div>
      {list.loading && !list.data && <Loading />}
      {list.data?.length === 0 && <Empty title="No requests yet" />}
      {!!list.data?.length && (
        <div className="table-wrap">
          <table className="hairline-table">
            <thead>
              <tr>
                <th>Tool</th>
                <th>Use case</th>
                <th>Urgency</th>
                <th>Status</th>
                <th>Requested</th>
              </tr>
            </thead>
            <tbody>
              {list.data.map((r) => (
                <tr key={r.id}>
                  <td>{r.tool_name}</td>
                  <td className="muted">{r.use_case ?? "—"}</td>
                  <td className="muted">{r.urgency}</td>
                  <td>
                    <Tag strong={r.status === "available"}>{STATUS_WORD[r.status] ?? r.status}</Tag>
                    {r.decline_reason && <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>{r.decline_reason}</div>}
                  </td>
                  <td className="muted tabular">{new Date(r.created_at).toLocaleDateString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <RequestModal open={open} onClose={() => setOpen(false)} onDone={() => void list.reload()} />
    </>
  );
}
