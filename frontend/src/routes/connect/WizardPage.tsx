import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import { AccessEditor } from "../../components/AccessEditor";
import { DataTree } from "../../components/DataTree";
import { Hairline } from "../../components/Hairline";
import { coerceValues, initialValues, SchemaForm } from "../../components/SchemaForm";
import { TestChecklist } from "../../components/TestChecklist";
import { Button, CopyPill, ErrorNote, Field, Loading, Notice, Segmented, Stepper, TextInput } from "../../components/ui/ui";
import { ApiError } from "../../lib/api/client";
import { catalog as catalogApi, sources } from "../../lib/api/endpoints";
import type { CatalogEntry, JsonSchema, Schema, TestResult } from "../../lib/api/types";
import { useResource } from "../../lib/useResource";

const STEPS = ["Connect", "Test", "Choose data", "Access", "Review"];

export function EgressBox({ ips }: { ips: string[] }) {
  if (!ips.length) return null;
  return (
    <div className="egress-box">
      <div className="section-title">Allowlist these IPs</div>
      <p className="muted" style={{ fontSize: 12.5, marginTop: 6 }}>
        Persyst connects from these addresses. Allow them in your firewall or security group.
      </p>
      {ips.map((ip) => (
        <div key={ip} className="egress-ip">
          <span>{ip}</span>
          <CopyPill value={ip} />
        </div>
      ))}
    </div>
  );
}

export function WizardPage() {
  const { presetId } = useParams();
  const cat = useResource(() => catalogApi.get(), []);
  const entry = cat.data?.entries.find((e) => e.id === presetId);
  if (cat.loading && !cat.data) return <Loading />;
  if (!entry || entry.status === "coming_soon" || !entry.config_schema) {
    return (
      <div className="section">
        <Notice tone="warning">This connector isn't available yet.</Notice>
        <p style={{ marginTop: 16 }}>
          <Link to="/connect/new">Back to the catalog</Link>
        </p>
      </div>
    );
  }
  return <Wizard entry={entry} egress={cat.data?.egress_ips ?? []} />;
}

function Wizard({ entry, egress }: { entry: CatalogEntry; egress: string[] }) {
  const navigate = useNavigate();
  const configSchema = entry.config_schema as JsonSchema;
  const secretSchema = entry.secret_schema as JsonSchema;
  const [step, setStep] = useState(0);
  const [sourceId, setSourceId] = useState<string | null>(null);
  const [name, setName] = useState(entry.name);
  const [description, setDescription] = useState("");
  const [profile, setProfile] = useState(entry.profile_choices[0] ?? "");
  const [config, setConfig] = useState(() => initialValues(configSchema));
  const [secret, setSecret] = useState(() => initialValues(secretSchema));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError>();
  const [result, setResult] = useState<TestResult | null>(null);
  const [schema, setSchema] = useState<Schema | null>(null);
  const [exposedCount, setExposedCount] = useState(0);
  const [accessLabel, setAccessLabel] = useState("All members");

  const guard = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(undefined);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "network", "Something went wrong."));
    } finally {
      setBusy(false);
    }
  };

  const saveAndTest = () =>
    guard(async () => {
      let id = sourceId;
      const cfg = coerceValues(configSchema, config);
      const sec = coerceValues(secretSchema, secret);
      if (!id) {
        const created = await sources.create({
          preset_id: entry.id,
          name: name.trim(),
          description: description.trim() || null,
          profile: entry.profile_choices.length ? profile : null,
          config: cfg,
          secret: sec,
        });
        id = created.id;
        setSourceId(id);
      } else {
        await sources.update(id, { name: name.trim(), description: description.trim() || null, config: cfg });
        if (Object.values(sec).some((v) => v !== "" && v !== undefined)) await sources.replaceSecret(id, sec);
      }
      setStep(1);
      setResult(null);
      const r = await sources.test(id);
      setResult(r);
      if (r.report.stages.every((s) => s.status !== "failed")) setSchema(await sources.schema(id));
    });

  const retest = () =>
    guard(async () => {
      if (!sourceId) return;
      setResult(null);
      const r = await sources.test(sourceId);
      setResult(r);
      if (r.report.stages.every((s) => s.status !== "failed")) setSchema(await sources.schema(sourceId));
    });

  const ok = !!result && result.report.stages.every((s) => s.status !== "failed");
  const secretRequiredMissing = useMemo(
    () => !sourceId && (secretSchema.required ?? []).some((k) => !secret[k]),
    [secret, secretSchema.required, sourceId],
  );

  return (
    <>
      <div className="page-head">
        <div>
          <div className="micro">{entry.name}</div>
          <h1 className="page-title" style={{ marginTop: 6 }}>
            Connect {entry.name}
          </h1>
        </div>
        <Stepper steps={STEPS} current={step} />
      </div>

      {step === 0 && (
        <div className="wizard">
          <div className="wizard-main">
            <ErrorNote error={error && !error.fields.length ? error : null} />
            <div className="schema-form-group">
              <Field label="Name" htmlFor="src-name" required error={error?.fieldError("name") ?? (error?.code === "name_taken" ? error.message : undefined)}>
                <TextInput id="src-name" value={name} onChange={(e) => setName(e.target.value)} />
              </Field>
              <Field label="Description" htmlFor="src-desc" hint="Optional. Helps your team pick the right source.">
                <TextInput id="src-desc" value={description} onChange={(e) => setDescription(e.target.value)} />
              </Field>
            </div>
            {entry.profile_choices.length > 0 && (
              <Field label="Database type">
                <Segmented
                  id="profile"
                  label="Database type"
                  value={profile}
                  onChange={setProfile}
                  options={entry.profile_choices.map((p) => ({ value: p, label: p === "postgres" ? "PostgreSQL protocol" : "MySQL protocol" }))}
                />
              </Field>
            )}
            <Hairline />
            <SchemaForm schema={configSchema} values={config} onChange={setConfig} error={error} errorPrefix="config" idPrefix="cfg" />
            <Hairline />
            <SchemaForm
              schema={secretSchema}
              values={secret}
              onChange={setSecret}
              error={error}
              errorPrefix="secret"
              idPrefix="sec"
              keepSecrets={!!sourceId}
            />
            <div className="actions">
              <Button variant="primary" busy={busy} onClick={() => void saveAndTest()} disabled={!name.trim() || secretRequiredMissing}>
                Test connection
              </Button>
              <Button onClick={() => navigate("/connect/new")}>Cancel</Button>
            </div>
          </div>
          <aside className="wizard-aside">
            <EgressBox ips={egress} />
            {entry.help && (
              <div>
                <div className="section-title" style={{ marginBottom: 8 }}>
                  Recommended setup
                </div>
                <pre className="help-box">{entry.help.trim()}</pre>
              </div>
            )}
            {entry.docs_url && (
              <a href={entry.docs_url} target="_blank" rel="noreferrer noopener" style={{ fontSize: 13 }}>
                {entry.name} docs ↗
              </a>
            )}
            <p className="muted" style={{ fontSize: 12.5 }}>
              Credentials are encrypted with your company's own key and are never shown again or sent to the AI.
            </p>
          </aside>
        </div>
      )}

      {step === 1 && (
        <div className="section" style={{ maxWidth: 640 }}>
          <ErrorNote error={error} />
          <TestChecklist report={result?.report} running={busy && !result} />
          <div className="actions" style={{ marginTop: 20 }}>
            {ok ? (
              <Button variant="primary" onClick={() => setStep(2)} disabled={!schema}>
                Choose data
              </Button>
            ) : (
              <Button variant="primary" onClick={() => setStep(0)} disabled={busy}>
                Edit connection
              </Button>
            )}
            <Button onClick={() => void retest()} busy={busy && !!result} disabled={!sourceId}>
              Test again
            </Button>
          </div>
        </div>
      )}

      {step === 2 && schema && sourceId && (
        <div className="section">
          <p className="muted" style={{ fontSize: 14, marginBottom: 20, maxWidth: 620 }}>
            Choose the tables the AI may query. Untick columns to hide them (they don't exist as far as the AI is concerned).
            Descriptions make answers much more accurate.
          </p>
          <ErrorNote error={error} />
          <DataTree
            schema={schema}
            saving={busy}
            saveLabel="Save and continue"
            onSave={(exposure) =>
              void guard(async () => {
                const s = await sources.setExposure(sourceId, exposure);
                setExposedCount(s.objects.filter((o) => o.exposed).length);
                setStep(3);
              })
            }
          />
        </div>
      )}

      {step === 3 && sourceId && (
        <div className="section" style={{ maxWidth: 640 }}>
          <ErrorNote error={error} />
          <AccessEditor
            initial={{ scope: "all", user_ids: [] }}
            saving={busy}
            saveLabel="Save and continue"
            onSave={(value) =>
              void guard(async () => {
                await sources.setAccess(sourceId, value);
                setAccessLabel(value.scope === "all" ? "All members" : `${value.user_ids.length} selected people`);
                setStep(4);
              })
            }
          />
        </div>
      )}

      {step === 4 && sourceId && (
        <div className="section" style={{ maxWidth: 640 }}>
          <dl className="kv">
            <dt>Name</dt>
            <dd>{name}</dd>
            <dt>Type</dt>
            <dd>{entry.name}</dd>
            <dt>Host</dt>
            <dd className="mono">
              {String(config.host ?? "")}:{String(config.port ?? "")} / {String(config.database ?? "")}
            </dd>
            <dt>Exposed</dt>
            <dd>{exposedCount} tables and views</dd>
            <dt>Access</dt>
            <dd>{accessLabel}</dd>
          </dl>
          {exposedCount === 0 && (
            <div style={{ marginTop: 16 }}>
              <Notice tone="warning">Nothing is exposed yet, so the AI can't use this source. You can choose tables later.</Notice>
            </div>
          )}
          <div className="actions" style={{ marginTop: 24 }}>
            <Button variant="primary" onClick={() => navigate(`/connect/sources/${sourceId}`)}>
              Finish
            </Button>
            <Button onClick={() => navigate("/")}>Ask a question</Button>
          </div>
        </div>
      )}
    </>
  );
}
