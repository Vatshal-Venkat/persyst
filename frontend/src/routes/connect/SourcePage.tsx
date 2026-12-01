import { useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router";

import { AccessEditor } from "../../components/AccessEditor";
import { DataTree } from "../../components/DataTree";
import { FilesPanel } from "../../components/FilesPanel";
import { coerceValues, SchemaForm } from "../../components/SchemaForm";
import { SOURCE_STATUS_LABEL, StatusOrb, sourceOrbState } from "../../components/StatusOrb";
import { TestChecklist } from "../../components/TestChecklist";
import { Button, ErrorNote, Field, Loading, Modal, Notice, Tabs, TextInput } from "../../components/ui/ui";
import { ApiError } from "../../lib/api/client";
import { catalog as catalogApi, sources } from "../../lib/api/endpoints";
import type { JsonSchema, Schema, Source } from "../../lib/api/types";
import { authHiddenFields, engineCopy, omitKeys } from "../../lib/engines";
import { relativeTime } from "../../lib/format";
import { useResource, type Resource } from "../../lib/useResource";

type Tab = "overview" | "files" | "data" | "access" | "settings";

/** Config values as short text: lists of objects become counts, pasted documents a size. */
export function configText(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (Array.isArray(v)) {
    if (!v.length) return "—";
    return v.every((x) => typeof x !== "object") ? v.join(", ") : `${v.length} defined`;
  }
  if (typeof v === "object") {
    const keys = Object.keys(v as object);
    return keys.length ? keys.join(", ") : "—";
  }
  const s = String(v);
  return s.length > 120 ? `${s.slice(0, 60)}… (${s.length.toLocaleString()} characters)` : s;
}

export function SourcePage() {
  const { sourceId = "" } = useParams();
  const navigate = useNavigate();
  const source = useResource(() => sources.get(sourceId), [sourceId]);
  const schema = useResource(() => sources.schema(sourceId), [sourceId]);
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
  const isFiles = s.engine === "files";
  const copy = engineCopy(s.engine);
  const reviewCount = schema.data?.objects.filter((o) => o.needs_review).length ?? 0;
  const hasSecrets = Object.keys((entry?.secret_schema as JsonSchema | null)?.properties ?? {}).length > 0;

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
            <span className={`status-word status-word-${s.status}`}>{SOURCE_STATUS_LABEL[s.status]}</span> ·{" "}
            {s.exposed_count} exposed
            {reviewCount ? ` · ${reviewCount} need${reviewCount === 1 ? "s" : ""} review` : ""}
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
                void schema.reload();
                setTab("overview");
              })
            }
          >
            {isFiles ? "Check files" : "Test connection"}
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

      {reviewCount > 0 && tab !== "data" && (
        <div style={{ marginTop: 16 }}>
          <Notice tone="warning">
            <span>
              {reviewCount === 1 ? "1 exposed item has" : `${reviewCount} exposed items have`} changed at the source since you enabled{" "}
              {reviewCount === 1 ? "it" : "them"}. The AI can't use {reviewCount === 1 ? "it" : "them"} until you review and save.{" "}
            </span>
            <button type="button" className="link-btn" onClick={() => setTab("data")}>
              Review now
            </button>
          </Notice>
        </div>
      )}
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
            ...(isFiles ? [{ value: "files" as const, label: "Files" }] : []),
            { value: "data", label: reviewCount ? `${copy.dataTab} · ${reviewCount} to review` : copy.dataTab },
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
              <TestChecklist report={s.last_test} running={busy === "test"} engine={s.engine} />
            </div>
          ) : (
            <Notice>{isFiles ? "No files yet. Upload a CSV or Excel file on the Files tab." : `Not tested yet. Test the connection to discover ${copy.objects}.`}</Notice>
          )}
          {(Object.keys(s.config).length > 0 || hasSecrets) && (
            <dl className="kv" style={{ marginTop: 28 }}>
              {Object.entries(s.config).map(([k, v]) => (
                <div key={k} style={{ display: "contents" }}>
                  <dt>{k.replace(/_/g, " ")}</dt>
                  <dd className="mono">{configText(v)}</dd>
                </div>
              ))}
              {hasSecrets && (
                <>
                  <dt>credentials</dt>
                  <dd className="muted">{s.secret_fields.length ? "Stored encrypted (never shown)" : "None stored"}</dd>
                </>
              )}
            </dl>
          )}
        </div>
      )}

      {tab === "files" && isFiles && (
        <div className="section" style={{ maxWidth: 760 }}>
          <FilesPanel
            sourceId={s.id}
            onChanged={() => {
              void source.reload();
              void schema.reload();
            }}
          />
        </div>
      )}

      {tab === "data" && (
        <DataTab
          sourceId={s.id}
          engine={s.engine}
          schema={schema}
          connected={s.status === "connected"}
          onSaved={() => void source.reload()}
          onFiles={isFiles ? () => setTab("files") : undefined}
        />
      )}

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

function DataTab({
  sourceId,
  engine,
  schema,
  connected,
  onSaved,
  onFiles,
}: {
  sourceId: string;
  engine: string;
  schema: Resource<Schema>;
  connected: boolean;
  onSaved: () => void;
  onFiles?: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError>();
  const [saved, setSaved] = useState(false);
  const [version, setVersion] = useState(0);
  const copy = engineCopy(engine);

  const act = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setError(undefined);
    setSaved(false);
    try {
      await fn();
    } catch (e) {
      const err = e instanceof ApiError ? e : new ApiError(0, "network", "Something went wrong.");
      if (err.code === "schema_changed") {
        // The source changed under the admin's feet: reload and let them review the new definitions.
        await schema.reload();
        setVersion((v) => v + 1);
        setError(new ApiError(err.status, err.code, "Some items changed at the source while you were editing. The latest definitions are loaded below; review them and save again."));
      } else setError(err);
    } finally {
      setBusy(null);
    }
  };

  if (!schema.data) return schema.error ? <ErrorNote error={schema.error} /> : <Loading />;
  return (
    <div className="section">
      <div className="section-head">
        <span className="muted" style={{ fontSize: 13 }}>
          {schema.data.synced_at ? `Synced ${relativeTime(schema.data.synced_at)}` : "Not synced yet"}
          {schema.data.truncated ? " · showing the first 2,000 objects" : ""}
        </span>
        <span className="spacer" />
        {onFiles && <Button onClick={onFiles}>Manage files</Button>}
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
          Refresh
        </Button>
      </div>
      <ErrorNote error={error && (!error.fields.length || error.code === "schema_changed") ? error : null} />
      {saved && (
        <div style={{ marginBottom: 12 }}>
          <Notice>Saved. The AI now sees exactly what's selected.</Notice>
        </div>
      )}
      {schema.data.objects.length === 0 ? (
        <Notice>{copy.empty}</Notice>
      ) : (
        <DataTree
          key={`${schema.data.version}-${version}`}
          schema={schema.data}
          saving={busy === "save"}
          error={error}
          onSave={(exposure) =>
            void act("save", async () => {
              schema.setData(await sources.setExposure(sourceId, exposure));
              setVersion((v) => v + 1);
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
  const hidden = useMemo(() => authHiddenFields(config), [config]);
  // Changing where the source points clears its stored credentials (backend rule).
  const ADDRESS_KEYS = ["host", "port", "base_url", "url", "openapi_url", "account", "scheme"];
  const addressChanged = ADDRESS_KEYS.some((k) => k in config && String(config[k] ?? "") !== String(source.config[k] ?? ""));

  const save = async () => {
    setBusy(true);
    setError(undefined);
    try {
      let updated = await sources.update(source.id, {
        name: name.trim(),
        description: description.trim() || null,
        config: omitKeys(coerceValues(configSchema, config), hidden.config),
      });
      const sec = omitKeys(coerceValues(secretSchema, secret), hidden.secret);
      const replacing = Object.values(sec).some((v) => v !== "" && v !== undefined && v !== null);
      if (replacing) updated = await sources.replaceSecret(source.id, sec);
      setSecret({});
      // Changing host/base_url/url clears stored credentials (backend) so they can't be sent to a new address.
      const cleared = source.secret_fields.length > 0 && updated.secret_fields.length === 0;
      onSaved(
        updated,
        cleared
          ? "Saved. The address changed, so the stored credentials were cleared. Enter them again below, then test the connection."
          : updated.status === "draft"
            ? "Saved. Connection details changed, so test the connection again."
            : "Saved.",
      );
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
          <SchemaForm schema={configSchema} values={config} onChange={setConfig} error={error} errorPrefix="config" idPrefix="set-cfg" hidden={hidden.config} />
        )}
        {secretSchema && (
          <SchemaForm
            schema={secretSchema}
            values={secret}
            onChange={setSecret}
            error={error}
            errorPrefix="secret"
            idPrefix="set-sec"
            keepSecrets={source.secret_fields.length > 0}
            hidden={hidden.secret}
          />
        )}
        {addressChanged && source.secret_fields.length > 0 && (
          <Notice tone="warning">
            You changed the address. Saving clears the stored credentials so they're never sent to a new place; enter them again above (or
            right after saving) and test the connection.
          </Notice>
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
          Removes the connection, its stored credentials{source.engine === "files" ? ", uploaded files" : ""} and what's exposed. Past answers keep
          their results.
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
