/** People, usage, audit log, and the onboarding checklist. */
import gsap from "gsap";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { Button, CopyPill, Empty, ErrorNote, Field, Loading, Modal, Notice, Segmented, Tag, TextInput } from "../../components/ui/ui";
import { audit, chat, sources, users as usersApi } from "../../lib/api/endpoints";
import type { User } from "../../lib/api/types";
import { useAuth } from "../../lib/auth";
import { compact, integer, relativeTime } from "../../lib/format";
import { prefersReducedMotion } from "../../lib/theme";
import { useAction, useResource } from "../../lib/useResource";

// ---------------------------------------------------------------- onboarding

export function WelcomePage() {
  const { me } = useAuth();
  const list = useResource(() => sources.list(), []);
  const people = useResource(() => usersApi.list(), []);
  const convs = useResource(() => chat.conversations(), []);
  const [exposed, setExposed] = useState(false);

  useEffect(() => {
    const first = list.data?.find((s) => s.status === "connected");
    if (first) void sources.get(first.id).then((s) => setExposed(s.exposed_count > 0));
  }, [list.data]);

  const steps = [
    { title: "Connect a source", done: !!list.data?.some((s) => s.status === "connected"), to: "/connect/new", cta: "Add connector" },
    { title: "Choose what the AI can see", done: exposed, to: "/connect", cta: "Open connectors" },
    { title: "Add your team", done: (people.data?.length ?? 0) > 1, to: "/connect/users", cta: "Invite people" },
    { title: "Ask your first question", done: (convs.data?.length ?? 0) > 0, to: "/", cta: "Ask" },
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Workspace · Getting started</span>
          <h1 className="page-title">Welcome{me ? `, ${me.user.full_name.split(" ")[0]}` : ""}.</h1>
          <p className="page-subtitle">Four steps to your first answer.</p>
        </div>
        {me && (
          <div className="row">
            <span className="micro">Tenant ID</span>
            <span className="tenant-code">{me.tenant.tenant_id}</span>
            <CopyPill value={me.tenant.tenant_id} />
          </div>
        )}
      </div>
      {steps.map((s, i) => (
        <div key={s.title} className="onboard-row">
          <span className="onboard-num">{String(i + 1).padStart(2, "0")}</span>
          <span className={`onboard-orb${s.done ? " is-done" : ""}`} aria-label={s.done ? "Done" : "To do"} />
          <span className="onboard-title">{s.title}</span>
          <Link to={s.to} style={{ fontSize: 13 }}>
            {s.done ? "Done" : s.cta}
          </Link>
        </div>
      ))}
    </>
  );
}

// ---------------------------------------------------------------- people

export function PeoplePage() {
  const { me } = useAuth();
  const list = useResource(() => usersApi.list(), []);
  const invites = useResource(() => usersApi.invitations(), []);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const change = async (u: User, body: Parameters<typeof usersApi.update>[1]) => {
    setError(null);
    try {
      const updated = await usersApi.update(u.id, body);
      list.setData((prev) => (prev ?? []).map((x) => (x.id === u.id ? updated : x)));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't update.");
    }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Workspace · Team</span>
          <h1 className="page-title">People</h1>
          <p className="page-subtitle">
            Teammates sign in with your Tenant ID <span className="tenant-code">{me?.tenant.tenant_id}</span>, their username and password.
          </p>
        </div>
        <div className="actions">
          <Button onClick={() => setCreateOpen(true)}>Create account</Button>
          <Button variant="primary" onClick={() => setInviteOpen(true)}>
            Invite by email
          </Button>
        </div>
      </div>
      {error && (
        <div style={{ marginTop: 16 }}>
          <Notice tone="warning">{error}</Notice>
        </div>
      )}
      {list.loading && !list.data && <Loading />}
      {list.data && (
        <div className="table-wrap section">
          <table className="hairline-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Username</th>
                <th>Role</th>
                <th>Status</th>
                <th>Last sign-in</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {list.data.map((u) => (
                <tr key={u.id}>
                  <td>
                    {u.full_name}
                    <div className="muted" style={{ fontSize: 12 }}>
                      {u.email}
                    </div>
                  </td>
                  <td className="mono">@{u.username}</td>
                  <td>
                    <Segmented
                      id={`role-${u.id}`}
                      label={`Role of ${u.username}`}
                      value={u.role}
                      onChange={(role) => void change(u, { role })}
                      options={[
                        { value: "member", label: "Member" },
                        { value: "admin", label: "Admin" },
                      ]}
                    />
                  </td>
                  <td>
                    {u.status === "active" ? <span className="micro">Active</span> : <Tag>Disabled</Tag>}
                    {u.must_change_password && <div className="muted" style={{ fontSize: 12 }}>temporary password</div>}
                  </td>
                  <td className="muted">{u.last_login_at ? relativeTime(u.last_login_at) : "never"}</td>
                  <td style={{ textAlign: "right" }}>
                    {u.id !== me?.user.id && (
                      <button type="button" className="text-btn" onClick={() => void change(u, { status: u.status === "active" ? "disabled" : "active" })}>
                        {u.status === "active" ? "Disable" : "Enable"}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!!invites.data?.length && (
        <div className="section">
          <div className="section-title" style={{ marginBottom: 12 }}>
            Pending invitations
          </div>
          <table className="hairline-table">
            <tbody>
              {invites.data.map((i) => (
                <tr key={i.id}>
                  <td>{i.email}</td>
                  <td className="muted">{i.role}</td>
                  <td className="muted">expires {relativeTime(i.expires_at).replace(" ago", "")}</td>
                  <td style={{ textAlign: "right" }}>
                    <button type="button" className="text-btn" onClick={() => void usersApi.revokeInvite(i.id).then(invites.reload)}>
                      Revoke
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <InviteModal open={inviteOpen} onClose={() => setInviteOpen(false)} onDone={() => void invites.reload()} />
      <CreateUserModal open={createOpen} onClose={() => setCreateOpen(false)} onDone={() => void list.reload()} />
    </>
  );
}

function InviteModal({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"member" | "admin">("member");
  const action = useAction(usersApi.invite);
  const [sent, setSent] = useState(false);
  useEffect(() => {
    if (open) {
      setSent(false);
      setEmail("");
    }
  }, [open]);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Invite by email"
      footer={
        sent ? (
          <Button variant="primary" onClick={onClose}>
            Done
          </Button>
        ) : (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button
              variant="primary"
              busy={action.pending}
              disabled={!email}
              onClick={async () => {
                if (await action.run({ email, role })) {
                  setSent(true);
                  onDone();
                }
              }}
            >
              Send invitation
            </Button>
          </>
        )
      }
    >
      {sent ? (
        <Notice>Invitation sent. The link works for 72 hours; they'll choose their own username and password.</Notice>
      ) : (
        <>
          <ErrorNote error={action.error && !action.error.fields.length ? action.error : null} />
          <Field label="Email" htmlFor="inv-email" error={action.error?.fieldError("email")}>
            <TextInput id="inv-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus />
          </Field>
          <Field label="Role">
            <Segmented id="inv-role" label="Role" value={role} onChange={setRole} options={[{ value: "member", label: "Member" }, { value: "admin", label: "Admin" }]} />
          </Field>
        </>
      )}
    </Modal>
  );
}

function CreateUserModal({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => void }) {
  const [form, setForm] = useState({ full_name: "", username: "", email: "", temporary_password: "", role: "member" as "member" | "admin" });
  const action = useAction(usersApi.create);
  const err = action.error;
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Create account"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            busy={action.pending}
            disabled={!form.full_name || !form.username || !form.email || form.temporary_password.length < 12}
            onClick={async () => {
              if (await action.run(form)) {
                onDone();
                onClose();
                setForm({ full_name: "", username: "", email: "", temporary_password: "", role: "member" });
              }
            }}
          >
            Create
          </Button>
        </>
      }
    >
      <p className="muted" style={{ fontSize: 13 }}>
        Share the temporary password privately. They'll be asked to choose their own at first sign-in.
      </p>
      <ErrorNote error={err && !err.fields.length ? err : null} />
      <Field label="Full name" htmlFor="cu-name" error={err?.fieldError("full_name")}>
        <TextInput id="cu-name" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} />
      </Field>
      <Field label="Username" htmlFor="cu-user" error={err?.fieldError("username")}>
        <TextInput id="cu-user" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
      </Field>
      <Field label="Email" htmlFor="cu-email" error={err?.fieldError("email")}>
        <TextInput id="cu-email" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />
      </Field>
      <Field label="Temporary password" htmlFor="cu-pw" hint="At least 12 characters">
        <TextInput id="cu-pw" value={form.temporary_password} onChange={(e) => setForm({ ...form, temporary_password: e.target.value })} />
      </Field>
      <Field label="Role">
        <Segmented id="cu-role" label="Role" value={form.role} onChange={(role) => setForm({ ...form, role })} options={[{ value: "member", label: "Member" }, { value: "admin", label: "Admin" }]} />
      </Field>
    </Modal>
  );
}

// ---------------------------------------------------------------- usage

function CountUp({ value, format = integer }: { value: number; format?: (n: number) => string }) {
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (prefersReducedMotion()) {
      el.textContent = format(value);
      return;
    }
    const counter = { n: 0 };
    const tween = gsap.to(counter, {
      n: value,
      duration: 1.1,
      ease: "expo.out",
      onUpdate: () => {
        el.textContent = format(Math.round(counter.n));
      },
    });
    return () => {
      tween.kill();
    };
  }, [value, format]);
  return <span ref={ref}>{format(0)}</span>;
}

export function UsagePage() {
  const usage = useResource(() => chat.usage(), []);
  const u = usage.data;
  if (!u) return <Loading />;
  const used = u.input_tokens + u.output_tokens;
  const maxUser = Math.max(1, ...u.by_user.map((x) => x.tokens));
  const maxSource = Math.max(1, ...u.by_source.map((x) => x.queries));
  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Workspace · Usage</span>
          <h1 className="page-title">Usage</h1>
          <p className="page-subtitle">This month, since {new Date(u.month_start).toLocaleDateString()}.</p>
        </div>
      </div>
      <div className="stat-row">
        <div>
          <div className="section-title">Allowance used</div>
          <div className="stat-value">
            <CountUp value={Math.round(u.used_percent)} />%
          </div>
          <div className="bar" style={{ marginTop: 12 }} aria-hidden="true">
            <span style={{ width: `${Math.min(100, u.used_percent)}%` }} />
          </div>
        </div>
        <div>
          <div className="section-title">Tokens</div>
          <div className="stat-value">
            <CountUp value={used} format={compact} />
          </div>
          <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>
            of {compact(u.quota_tokens)}
          </div>
        </div>
        <div>
          <div className="section-title">Estimated cost</div>
          <div className="stat-value">${Number(u.cost_usd).toFixed(2)}</div>
        </div>
      </div>
      <div className="section">
        <div className="section-title" style={{ marginBottom: 12 }}>
          By person
        </div>
        {u.by_user.length === 0 ? (
          <Empty title="No questions yet this month" />
        ) : (
          <table className="hairline-table">
            <tbody>
              {u.by_user.map((x) => (
                <tr key={x.user_id ?? "none"}>
                  <td>{x.username ? `@${x.username}` : "Deleted user"}</td>
                  <td className="muted tabular">{integer(x.questions)} questions</td>
                  <td className="muted tabular">{compact(x.tokens)} tokens</td>
                  <td className="bar-cell">
                    <div className="bar">
                      <span style={{ width: `${(x.tokens / maxUser) * 100}%` }} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <div className="section">
        <div className="section-title" style={{ marginBottom: 12 }}>
          By source
        </div>
        {u.by_source.length === 0 ? (
          <Empty title="No queries yet this month" />
        ) : (
          <table className="hairline-table">
            <tbody>
              {u.by_source.map((x) => (
                <tr key={x.source_id ?? x.source_name ?? "none"}>
                  <td>{x.source_name ?? "Deleted source"}</td>
                  <td className="muted tabular">{integer(x.queries)} queries</td>
                  <td className="muted tabular">{x.failed ? `${integer(x.failed)} blocked or failed` : ""}</td>
                  <td className="bar-cell">
                    <div className="bar">
                      <span style={{ width: `${(x.queries / maxSource) * 100}%` }} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}

// ---------------------------------------------------------------- audit

export function AuditPage() {
  const events = useResource(() => audit.list(), []);
  return (
    <>
      <div className="page-head">
        <div>
          <span className="micro page-eyebrow">Workspace · Security</span>
          <h1 className="page-title">Audit log</h1>
          <p className="page-subtitle">Sign-ins, people, connector and data-access changes, newest first.</p>
        </div>
      </div>
      {events.loading && !events.data && <Loading />}
      {events.data && (
        <div className="table-wrap section">
          <table className="hairline-table">
            <thead>
              <tr>
                <th>When</th>
                <th>Action</th>
                <th>Details</th>
                <th>IP</th>
              </tr>
            </thead>
            <tbody>
              {events.data.map((e) => (
                <tr key={e.id}>
                  <td className="muted tabular" style={{ whiteSpace: "nowrap" }}>
                    {relativeTime(e.created_at)}
                  </td>
                  <td className="mono" style={{ fontSize: 12.5 }}>
                    {e.action}
                  </td>
                  <td className="muted" style={{ fontSize: 12.5 }}>
                    {Object.entries(e.details)
                      .map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
                      .join(" · ") || "—"}
                  </td>
                  <td className="muted mono" style={{ fontSize: 12 }}>
                    {e.ip ?? "—"}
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
