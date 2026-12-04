/** Platform console for the Persyst team: companies (metadata only) and connector requests. */
import { useEffect, useRef, useState, type FormEvent } from "react";

import { StatusOrb } from "../../components/StatusOrb";
import { ThemeToggle } from "../../components/ThemeToggle";
import { Button, Empty, ErrorNote, Field, Loading, Notice, PasswordInput, Select, Tabs, Tag, TextArea, TextInput } from "../../components/ui/ui";
import { ApiError } from "../../lib/api/client";
import { platform } from "../../lib/api/endpoints";
import type { PlatformAdmin, RequestGroupDetail } from "../../lib/api/types";
import { relativeTime } from "../../lib/format";
import { SmoothScroll } from "../../lib/smoothScroll";
import { useAction, useResource } from "../../lib/useResource";
import { AuthLayout } from "../auth/AuthLayout";
import "../connect/connect.css";

export function PlatformApp() {
  const [admin, setAdmin] = useState<PlatformAdmin | null | undefined>(undefined);
  useEffect(() => {
    platform.me().then(setAdmin).catch(() => setAdmin(null));
  }, []);
  if (admin === undefined) return <Loading />;
  if (!admin) return <PlatformLogin onDone={setAdmin} />;
  return <Console admin={admin} onLogout={() => void platform.logout().then(() => setAdmin(null))} />;
}

function PlatformLogin({ onDone }: { onDone: (a: PlatformAdmin) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const login = useAction(platform.login);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const s = await login.run({ email, password });
    if (s) onDone(s.admin);
  };
  return (
    <AuthLayout title="Platform console" subtitle="Persyst staff only.">
      <form className="auth-form" onSubmit={submit}>
        <ErrorNote error={login.error} />
        <Field label="Email" htmlFor="p-email">
          <TextInput id="p-email" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus autoComplete="username" />
        </Field>
        <Field label="Password" htmlFor="p-pw">
          <PasswordInput id="p-pw" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
        </Field>
        <Button type="submit" variant="primary" busy={login.pending} disabled={!email || !password}>
          Sign in
        </Button>
      </form>
    </AuthLayout>
  );
}

type Tab = "tenants" | "requests";

function Console({ admin, onLogout }: { admin: PlatformAdmin; onLogout: () => void }) {
  const [tab, setTab] = useState<Tab>("tenants");
  const mainRef = useRef<HTMLElement>(null);
  return (
    <div className="shell">
      <header className="topbar">
        <div className="topbar-left row">
          <span className="wordmark">PERSYST</span>
          <span className="tag">Platform</span>
        </div>
        <div className="topbar-center">
          <Tabs
            id="platform"
            value={tab}
            onChange={setTab}
            tabs={[
              { value: "tenants", label: "Companies" },
              { value: "requests", label: "Connector requests" },
            ]}
          />
        </div>
        <div className="topbar-right">
          <span className="muted" style={{ fontSize: 12.5 }}>
            {admin.email}
          </span>
          <ThemeToggle />
          <Button onClick={onLogout}>Sign out</Button>
        </div>
      </header>
      <main className="shell-main" ref={mainRef}>
        <SmoothScroll wrapper={mainRef}>
          <div className="column-wide connect-page">{tab === "tenants" ? <Tenants /> : <Requests />}</div>
        </SmoothScroll>
      </main>
    </div>
  );
}

function Tenants() {
  const list = useResource(() => platform.tenants(), []);
  const [error, setError] = useState<string | null>(null);
  const toggle = async (id: string, suspended: boolean) => {
    setError(null);
    try {
      await (suspended ? platform.reactivate(id) : platform.suspend(id));
      await list.reload();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't update.");
    }
  };
  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Platform · Tenants</span>
          <h1 className="page-title">Companies</h1>
          <p className="page-subtitle">Metadata only. The console can't read any company's data or chats.</p>
        </div>
      </div>
      {error && <Notice tone="warning">{error}</Notice>}
      {list.loading && !list.data && <Loading />}
      {list.data && (
        <div className="table-wrap section">
          <table className="hairline-table">
            <thead>
              <tr>
                <th />
                <th>Company</th>
                <th>Tenant ID</th>
                <th>People</th>
                <th>Sources</th>
                <th>Registered</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {list.data.map((t) => (
                <tr key={t.id}>
                  <td>
                    <StatusOrb state={t.status === "active" ? "up" : "down"} label={t.status} />
                  </td>
                  <td>{t.name}</td>
                  <td className="tenant-code">{t.tenant_id}</td>
                  <td className="muted tabular">
                    {t.user_count} ({t.admin_count} admin)
                  </td>
                  <td className="muted tabular">
                    {t.connected_source_count}/{t.source_count} connected
                  </td>
                  <td className="muted">{relativeTime(t.created_at)}</td>
                  <td style={{ textAlign: "right" }}>
                    <button type="button" className="text-btn" onClick={() => void toggle(t.id, t.status === "suspended")}>
                      {t.status === "suspended" ? "Reactivate" : "Suspend"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

const STATUSES = ["requested", "planned", "in_progress", "available", "declined"];

function Requests() {
  const groups = useResource(() => platform.groups(), []);
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Platform · Requests</span>
          <h1 className="page-title">Connector requests</h1>
          <p className="page-subtitle">Grouped across companies, most requested first. Status changes notify every requester.</p>
        </div>
      </div>
      {groups.data?.length === 0 && <Empty title="No requests yet" />}
      {groups.data?.map((g) => (
        <button key={g.group_key} type="button" className="list-row" style={{ width: "100%", textAlign: "left" }} onClick={() => setSelected(g.group_key)}>
          <span className="tabular" style={{ fontSize: 13 }}>
            {g.request_count}
          </span>
          <span>{g.display_name}</span>
          <span className="muted hide-sm">{g.internal_notes ?? ""}</span>
          <span className="muted hide-sm">{relativeTime(g.updated_at)}</span>
          <Tag strong={g.status === "available"}>{g.status.replace("_", " ")}</Tag>
        </button>
      ))}
      {selected && <GroupEditor key={selected} groupKey={selected} onSaved={() => void groups.reload()} />}
    </>
  );
}

function GroupEditor({ groupKey, onSaved }: { groupKey: string; onSaved: () => void }) {
  const detail = useResource(() => platform.group(groupKey), [groupKey]);
  const [form, setForm] = useState<{ status: string; decline_reason: string; preset_id: string; internal_notes: string } | null>(null);
  const save = useAction((key: string, body: Parameters<typeof platform.updateGroup>[1]) => platform.updateGroup(key, body));
  useEffect(() => {
    const d: RequestGroupDetail | undefined = detail.data;
    if (d) setForm({ status: d.status, decline_reason: "", preset_id: d.preset_id ?? "", internal_notes: d.internal_notes ?? "" });
  }, [detail.data]);
  if (!detail.data || !form) return <Loading />;
  const d = detail.data;
  return (
    <div className="section">
      <div className="section-title">{d.display_name}</div>
      <table className="hairline-table" style={{ marginTop: 12 }}>
        <tbody>
          {d.requests.map((r) => (
            <tr key={r.id}>
              <td>
                {r.tenant_name} <span className="tenant-code muted">{r.tenant_id}</span>
              </td>
              <td className="muted">{r.use_case ?? "—"}</td>
              <td className="muted">{r.urgency}</td>
              <td className="muted">{r.using_workaround ? "using custom connector" : ""}</td>
              <td className="muted">{relativeTime(r.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="schema-form-group" style={{ marginTop: 20 }}>
        <Field label="Status" htmlFor="g-status">
          <Select id="g-status" value={form.status} onChange={(e) => setForm({ ...form, status: e.target.value })}>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s.replace("_", " ")}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Preset ID (when available)" htmlFor="g-preset">
          <TextInput id="g-preset" value={form.preset_id} onChange={(e) => setForm({ ...form, preset_id: e.target.value })} />
        </Field>
      </div>
      {form.status === "declined" && (
        <div style={{ marginTop: 16 }}>
          <Field label="Reason shown to requesters" htmlFor="g-reason">
            <TextInput id="g-reason" value={form.decline_reason} onChange={(e) => setForm({ ...form, decline_reason: e.target.value })} />
          </Field>
        </div>
      )}
      <div style={{ marginTop: 16 }}>
        <Field label="Internal notes" htmlFor="g-notes">
          <TextArea id="g-notes" value={form.internal_notes} onChange={(e) => setForm({ ...form, internal_notes: e.target.value })} />
        </Field>
      </div>
      <ErrorNote error={save.error} />
      <div className="actions" style={{ marginTop: 16 }}>
        <Button
          variant="primary"
          busy={save.pending}
          onClick={async () => {
            const updated = await save.run(groupKey, {
              status: form.status !== d.status ? form.status : undefined,
              decline_reason: form.decline_reason || null,
              preset_id: form.preset_id || null,
              internal_notes: form.internal_notes,
            });
            if (updated) {
              detail.setData(updated);
              onSaved();
            }
          }}
        >
          Save {form.status !== d.status ? "and notify requesters" : ""}
        </Button>
      </div>
    </div>
  );
}
