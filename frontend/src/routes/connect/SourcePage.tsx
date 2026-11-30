import { useState } from "react";
import { useNavigate, useParams } from "react-router";

import { AccessEditor } from "../../components/AccessEditor";
import { DataTree } from "../../components/DataTree";
import { coerceValues, SchemaForm } from "../../components/SchemaForm";
import { SOURCE_STATUS_LABEL, StatusOrb, sourceOrbState } from "../../components/StatusOrb";
import { TestChecklist } from "../../components/TestChecklist";
import { Button, ErrorNote, Field, Loading, Modal, Notice, Tabs, TextInput } from "../../components/ui/ui";
import { ApiError } from "../../lib/api/client";
import { catalog as catalogApi, sources } from "../../lib/api/endpoints";
import type { JsonSchema, Source } from "../../lib/api/types";
import { relativeTime } from "../../lib/format";
import { useResource } from "../../lib/useResource";

type Tab = "overview" | "data" | "access" | "settings";

export function SourcePage() {
  const { sourceId = "" } = useParams();
  const navigate = useNavigate();
  const source = useResource(() => sources.get(sourceId), [sourceId]);
  const cat = useResource(() => catalogApi.get(), []);
  const [tab, setTab] = useState<Tab>("overview");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError>();
  const [message, setMessage] = useState<string | null>(null);

  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setError(undefined);
    setMessage(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "network", "Something went wrong."));
    } finally {
      setBusy(null);
    }
  };

  if (source.error?.status === 404) {
    return (
      <div className="section">
        <Notice tone="warning">This source doesn't exist.</Notice>
      </div>
    );
  }
  const s = source.data;
  if (!s) return <Loading />;
  const entry = cat.data?.entries.find((e) => e.id === s.preset_id);

  return (
    <>
      <div className="page-head">
        <div>
          <div className="micro">{entry?.name ?? s.preset_id}</div>
          <div className="detail-title" style={{ marginTop: 6 }}>
            <StatusOrb state={sourceOrbState(s.status)} label={SOURCE_STATUS_LABEL[s.status]} />
            <h1 className="page-title">{s.name}</h1>
          </div>
          <p className="page-subtitle">
            {SOURCE_STATUS_LABEL[s.status]} · {s.exposed_count} exposed
            {s.schema_synced_at ? ` · synced ${relativeTime(s.schema_synced_at)}` : ""}
          </p>
        </div>
        <div className="actions">
          <Button
            variant="primary"
            busy={busy === "test"}
            onClick={() =>
              void run("test", async () => {
                const r = await sources.test(s.id);
                source.setData(r.source);
                setTab("overview");
              })
            }
          >
            Test connection
          </Button>
          {s.status === "disabled" ? (
            <Button busy={busy === "enable"} onClick={() => void run("enable", async () => source.setData(await sources.enable(s.id)))}>
              Enable
            </Button>
          ) : (
            <Button busy={busy === "disable"} onClick={() => void run("disable", async () => source.setData(await sources.disable(s.id)))}>
              Disable
            </Button>
          )}
        </div>
      </div>

      {error && (
        <div style={{ marginTop: 16 }}>
          <ErrorNote error={error} />
        </div>
      )}
      {message && (
        <div style={{ marginTop: 16 }}>
          <Notice>{message}</Notice>
        </div>
      )}

      <div style={{ marginTop: 12 }}>
        <Tabs
          id="source"
          value={tab}
          onChange={setTab}
          tabs={[
            { value: "overview", label: "Overview" },
            { value: "data", label: "Data" },
            { value: "access", label: "Access" },
            { value: "settings", label: "Settings" },
          ]}
        />
      </div>

      {tab === "overview" && (
        <div className="section" style={{ maxWidth: 680 }}>
          {s.last_error && s.status !== "connected" && <Notice tone="warning">{s.last_error}</Notice>}
          {s.last_test ? (
            <div className="gap-16" style={{ marginTop: 16 }}>
              <div className="section-title">Last test {s.last_tested_at ? `· ${relativeTime(s.last_tested_at)}` : ""}</div>
              <TestChecklist report={s.last_test} running={busy === "test"} />
            </div>
          ) : (
            <Notice>Not tested yet. Test the connection to discover tables.</Notice>
          )}
          <dl className="kv" style={{ marginTop: 28 }}>
            {Object.entries(s.config).map(([k, v]) => (
              <div key={k} style={{ display: "contents" }}>
                <dt>{k}</dt>
                <dd className="mono">{Array.isArray(v) ? v.join(", ") || "—" : String(v ?? "—")}</dd>
              </div>
            ))}
            <dt>credentials</dt>
            <dd className="muted">{s.secret_fields.length ? "Stored encrypted (never shown)" : "Missing"}</dd>
          </dl>
        </div>
      )}

      {tab === "data" && <DataTab sourceId={s.id} connected={s.status === "connected"} onSaved={() => void source.reload()} />}

      {tab === "access" && <AccessTab sourceId={s.id} />}

      {tab === "settings" && (
        <SettingsTab
          source={s}
          configSchema={(entry?.config_schema ?? null) as JsonSchema | null}
          secretSchema={(entry?.secret_schema ?? null) as JsonSchema | null}
          onSaved={(updated, msg) => {
            source.setData(updated);
            setMessage(msg);
          }}
          onDeleted={() => navigate("/connect")}
        />
      )}
    </>
  );
}

function DataTab({ sourceId, connected, onSaved }: { sourceId: string; connected: boolean; onSaved: () => void }) {
  const schema = useResource(() => sources.schema(sourceId), [sourceId]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError>();
  const [saved, setSaved] = useState(false);
  const [version, setVersion] = useState(0);

  const act = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setError(undefined);
    setSaved(false);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "network", "Something went wrong."));
    } finally {
      setBusy(null);
    }
  };

  if (!schema.data) return <Loading />;
  return (
    <div className="section">
      <div className="section-head">
        <span className="muted" style={{ fontSize: 13 }}>
          {schema.data.synced_at ? `Schema synced ${relativeTime(schema.data.synced_at)}` : "Not synced yet"}
          {schema.data.truncated ? " · showing the first 2,000 objects" : ""}
        </span>
        <span className="spacer" />
        <Button
          busy={busy === "refresh"}
          disabled={!connected}
          onClick={() =>
            void act("refresh", async () => {
              schema.setData(await sources.refreshSchema(sourceId));
              setVersion((v) => v + 1);
            })
          }
        >
          Refresh schema
        </Button>
      </div>
      <ErrorNote error={error} />
      {saved && (
        <div style={{ marginBottom: 12 }}>
          <Notice>Saved. The AI now sees exactly what's selected.</Notice>
        </div>
      )}
      {schema.data.objects.length === 0 ? (
        <Notice>No tables discovered yet. Test the connection first.</Notice>
      ) : (
        <DataTree
          key={`${schema.data.version}-${version}`}
          schema={schema.data}
          saving={busy === "save"}
          onSave={(exposure) =>
            void act("save", async () => {
              schema.setData(await sources.setExposure(sourceId, exposure));
              setSaved(true);
              onSaved();
            })
          }
        />
      )}
    </div>
  );
}

function AccessTab({ sourceId }: { sourceId: string }) {
  const access = useResource(() => sources.access(sourceId), [sourceId]);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  if (!access.data) return <Loading />;
  return (
    <div className="section" style={{ maxWidth: 640 }}>
      {saved && (
        <div style={{ marginBottom: 16 }}>
          <Notice>Access saved.</Notice>
        </div>
      )}
      <AccessEditor
        initial={access.data}
        saving={busy}
        onSave={async (value) => {
          setBusy(true);
          setSaved(false);
          try {
            access.setData(await sources.setAccess(sourceId, value));
            setSaved(true);
          } finally {
            setBusy(false);
          }
        }}
      />
    </div>
  );
}

function SettingsTab({
  source,
  configSchema,
  secretSchema,
  onSaved,
  onDeleted,
}: {
  source: Source;
  configSchema: JsonSchema | null;
  secretSchema: JsonSchema | null;
  onSaved: (s: Source, message: string) => void;
  onDeleted: () => void;
}) {
  const [name, setName] = useState(source.name);
  const [description, setDescription] = useState(source.description ?? "");
  const [config, setConfig] = useState<Record<string, unknown>>(source.config);
  const [secret, setSecret] = useState<Record<string, unknown>>({});
  const [error, setError] = useState<ApiError>();
  const [busy, setBusy] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [typed, setTyped] = useState("");

  const save = async () => {
    setBusy(true);
    setError(undefined);
    try {
      let updated = await sources.update(source.id, {
        name: name.trim(),
        description: description.trim() || null,
        config: coerceValues(configSchema, config),
      });
      const sec = coerceValues(secretSchema, secret);
      const replacing = Object.values(sec).some((v) => v !== "" && v !== undefined);
      if (replacing) updated = await sources.replaceSecret(source.id, sec);
      setSecret({});
      onSaved(updated, updated.status === "draft" ? "Saved. Connection details changed, so test the connection again." : "Saved.");
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "network", "Something went wrong."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="section" style={{ maxWidth: 720 }}>
      <div className="stack" style={{ gap: 20 }}>
        <ErrorNote error={error && !error.fields.length ? error : null} />
        <div className="schema-form-group">
          <Field label="Name" htmlFor="set-name" error={error?.code === "name_taken" ? error.message : error?.fieldError("name")}>
            <TextInput id="set-name" value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Description" htmlFor="set-desc">
            <TextInput id="set-desc" value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
        </div>
        {configSchema && (
          <SchemaForm schema={configSchema} values={config} onChange={setConfig} error={error} errorPrefix="config" idPrefix="set-cfg" />
        )}
        {secretSchema && (
          <SchemaForm schema={secretSchema} values={secret} onChange={setSecret} error={error} errorPrefix="secret" idPrefix="set-sec" keepSecrets />
        )}
        <div className="actions">
          <Button variant="primary" busy={busy} onClick={() => void save()}>
            Save changes
          </Button>
        </div>
      </div>

      <div className="section" style={{ marginTop: 40, borderTop: "var(--hairline)" }}>
        <div className="section-title">Delete source</div>
        <p className="muted" style={{ fontSize: 13, margin: "8px 0 14px" }}>
          Removes the connection, its stored credentials and what's exposed. Past answers keep their results.
        </p>
        <Button variant="danger" onClick={() => setConfirmOpen(true)}>
          Delete {source.name}
        </Button>
      </div>

      <Modal
        open={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        title="Delete source"
        footer={
          <>
            <Button onClick={() => setConfirmOpen(false)}>Cancel</Button>
            <Button
              variant="danger"
              disabled={typed !== source.name}
              onClick={() => void sources.remove(source.id).then(onDeleted)}
            >
              Delete permanently
            </Button>
          </>
        }
      >
        <p style={{ fontSize: 14 }}>
          This can't be undone. Type <strong>{source.name}</strong> to confirm.
        </p>
        <TextInput value={typed} onChange={(e) => setTyped(e.target.value)} aria-label="Type the source name to confirm" />
      </Modal>
    </div>
  );
}
