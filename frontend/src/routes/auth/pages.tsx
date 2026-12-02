import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";

import { ThinkingOrbs } from "../../components/orbs/ThinkingOrbs";
import { Button, Checkbox, CopyPill, ErrorNote, Field, Notice, PasswordInput, TextInput } from "../../components/ui/ui";
import { ApiError } from "../../lib/api/client";
import { auth } from "../../lib/api/endpoints";
import type { InvitePreview, Session } from "../../lib/api/types";
import { useAuth } from "../../lib/auth";
import { formatTenantInput } from "../../lib/format";
import { useAction } from "../../lib/useResource";
import { AuthLayout } from "./AuthLayout";

const REMEMBER_KEY = "persyst-tenant-id";

function remembered(): string {
  try {
    return localStorage.getItem(REMEMBER_KEY) ?? "";
  } catch {
    return "";
  }
}

function fieldErr(error: ApiError | undefined, name: string): string | undefined {
  return error?.fieldError(name);
}

// ---------------------------------------------------------------- login

export function LoginPage() {
  const { adopt } = useAuth();
  const navigate = useNavigate();
  const [tenantId, setTenantId] = useState(remembered);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(() => remembered() !== "");
  const login = useAction(auth.login);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const session = await login.run({ tenant_id: tenantId, username, password });
    if (!session) return;
    try {
      if (remember) localStorage.setItem(REMEMBER_KEY, tenantId);
      else localStorage.removeItem(REMEMBER_KEY);
    } catch {
      // storage unavailable
    }
    adopt(session);
    navigate(session.user.must_change_password ? "/change-password" : "/", { replace: true });
  };

  return (
    <AuthLayout
      title="Sign in"
      subtitle="Use your company's Tenant ID, your username and your password."
      footer={
        <>
          <Link to="/forgot-password">Forgot password</Link>
          <Link to="/forgot-tenant-id">Forgot Tenant ID</Link>
          <Link to="/register">Register your company</Link>
        </>
      }
    >
      <form className="auth-form" onSubmit={submit} noValidate>
        <ErrorNote error={login.error} />
        <Field label="Tenant ID" htmlFor="tenant">
          <TextInput
            id="tenant"
            mono
            autoComplete="organization"
            placeholder="XXXX-XXXX"
            value={tenantId}
            onChange={(e) => setTenantId(formatTenantInput(e.target.value))}
            required
            autoFocus={!tenantId}
          />
        </Field>
        <Field label="Username" htmlFor="username">
          <TextInput id="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus={!!tenantId} />
        </Field>
        <Field label="Password" htmlFor="password">
          <PasswordInput id="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        </Field>
        <Checkbox checked={remember} onChange={setRemember} label="Remember Tenant ID on this device" />
        <Button type="submit" variant="primary" busy={login.pending} disabled={!tenantId || !username || !password}>
          Sign in
        </Button>
      </form>
    </AuthLayout>
  );
}

// ---------------------------------------------------------------- register

export function RegisterPage() {
  const { adopt } = useAuth();
  const navigate = useNavigate();
  const [form, setForm] = useState({ company_name: "", full_name: "", email: "", username: "", password: "" });
  const [confirm, setConfirm] = useState("");
  const [done, setDone] = useState<Session | null>(null);
  const register = useAction(auth.register);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const mismatch = confirm.length > 0 && confirm !== form.password;
  const match = confirm.length > 0 && !mismatch && form.password.length > 0;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (mismatch) return;
    const session = await register.run(form);
    if (session) {
      try {
        localStorage.setItem(REMEMBER_KEY, session.tenant.tenant_id);
      } catch {
        // storage unavailable
      }
      setDone(session);
    }
  };

  if (done) {
    return (
      <AuthLayout title="Your company is set up" orbs={false}>
        <div className="tenant-reveal">
          <ThinkingOrbs size="medium" mood="check" />
          <div className="section-title" style={{ marginTop: 8 }}>
            Your Tenant ID
          </div>
          <div className="tenant-reveal-code fade-in" aria-label="Tenant ID">
            {done.tenant.tenant_id}
          </div>
          <CopyPill value={done.tenant.tenant_id} label="Copy Tenant ID" />
          <p className="auth-subtitle" style={{ marginTop: 18 }}>
            You'll need this to sign in. Share it with your team. We've also emailed it to you.
          </p>
          <div style={{ marginTop: 24 }}>
            <Button
              variant="primary"
              style={{ width: "100%" }}
              onClick={() => {
                adopt(done);
                navigate("/connect/welcome", { replace: true });
              }}
            >
              Continue
            </Button>
          </div>
        </div>
      </AuthLayout>
    );
  }

  const err = register.error;
  return (
    <AuthLayout
      title="Register your company"
      subtitle="You'll get a Tenant ID that you and your team use to sign in."
      footer={
        <span>
          Already registered? <Link to="/login">Sign in</Link>
        </span>
      }
    >
      <form className="auth-form" onSubmit={submit} noValidate>
        {err && !err.fields.length && <ErrorNote error={err} />}
        <Field label="Company name" htmlFor="company" error={fieldErr(err, "company_name")}>
          <TextInput id="company" autoComplete="organization" value={form.company_name} onChange={set("company_name")} required autoFocus />
        </Field>
        <Field label="Your full name" htmlFor="fullname" error={fieldErr(err, "full_name")}>
          <TextInput id="fullname" autoComplete="name" value={form.full_name} onChange={set("full_name")} required />
        </Field>
        <Field label="Work email" htmlFor="email" error={fieldErr(err, "email")}>
          <TextInput id="email" type="email" autoComplete="email" value={form.email} onChange={set("email")} required />
        </Field>
        <Field label="Username" htmlFor="uname" hint="3–32 letters, numbers, . _ or -" error={fieldErr(err, "username")}>
          <TextInput id="uname" autoComplete="username" value={form.username} onChange={set("username")} required />
        </Field>
        <Field label="Password" htmlFor="pw" hint="At least 12 characters" error={fieldErr(err, "password") ?? (err?.code === "weak_password" ? err.message : undefined)}>
          <PasswordInput id="pw" autoComplete="new-password" value={form.password} onChange={set("password")} required />
        </Field>
        <Field
          label="Confirm password"
          htmlFor="pw2"
          error={mismatch ? "Passwords don't match." : undefined}
          success={match ? "Passwords match." : undefined}
        >
          <PasswordInput
            id="pw2"
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            success={match}
            required
          />
        </Field>
        <Button type="submit" variant="primary" busy={register.pending} disabled={mismatch || Object.values(form).some((v) => !v)}>
          Create company
        </Button>
      </form>
    </AuthLayout>
  );
}

// ---------------------------------------------------------------- recovery

export function ForgotPasswordPage() {
  const [tenantId, setTenantId] = useState(remembered);
  const [ident, setIdent] = useState("");
  const action = useAction(auth.forgotPassword);
  const [sent, setSent] = useState(false);
  return (
    <AuthLayout title="Reset your password" footer={<Link to="/login">Back to sign in</Link>}>
      {sent ? (
        <Notice>If that account exists, we've emailed a reset link. It's valid for an hour.</Notice>
      ) : (
        <form
          className="auth-form"
          onSubmit={async (e) => {
            e.preventDefault();
            if (await action.run({ tenant_id: tenantId, username_or_email: ident })) setSent(true);
          }}
        >
          <ErrorNote error={action.error} />
          <Field label="Tenant ID" htmlFor="tenant">
            <TextInput id="tenant" mono value={tenantId} placeholder="XXXX-XXXX" onChange={(e) => setTenantId(formatTenantInput(e.target.value))} />
          </Field>
          <Field label="Username or email" htmlFor="ident">
            <TextInput id="ident" value={ident} onChange={(e) => setIdent(e.target.value)} autoFocus />
          </Field>
          <Button type="submit" variant="primary" busy={action.pending} disabled={!tenantId || !ident}>
            Email me a reset link
          </Button>
        </form>
      )}
    </AuthLayout>
  );
}

export function ForgotTenantIdPage() {
  const [email, setEmail] = useState("");
  const action = useAction(auth.forgotTenantId);
  const [sent, setSent] = useState(false);
  return (
    <AuthLayout title="Find your Tenant ID" subtitle="We'll email every Tenant ID linked to your address." footer={<Link to="/login">Back to sign in</Link>}>
      {sent ? (
        <Notice>If that email is registered, we've sent its Tenant ID(s).</Notice>
      ) : (
        <form
          className="auth-form"
          onSubmit={async (e) => {
            e.preventDefault();
            const res = await action.run({ email });
            if (res) setSent(true);
          }}
        >
          <ErrorNote error={action.error} />
          <Field label="Email" htmlFor="email" error={action.error?.fieldError("email")}>
            <TextInput id="email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus />
          </Field>
          <Button type="submit" variant="primary" busy={action.pending} disabled={!email}>
            Email my Tenant ID
          </Button>
        </form>
      )}
    </AuthLayout>
  );
}

export function ResetPasswordPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const token = params.get("token") ?? "";
  const [password, setPassword] = useState("");
  // run() resolves undefined on error, so map success to `true`.
  const action = useAction((body: { token: string; new_password: string }) => auth.resetPassword(body).then(() => true));
  const [done, setDone] = useState(false);
  return (
    <AuthLayout title="Choose a new password" footer={<Link to="/login">Back to sign in</Link>}>
      {done ? (
        <div className="auth-form">
          <Notice>Password updated. You've been signed out everywhere else.</Notice>
          <Button variant="primary" onClick={() => navigate("/login")}>
            Sign in
          </Button>
        </div>
      ) : (
        <form
          className="auth-form"
          onSubmit={async (e) => {
            e.preventDefault();
            if (await action.run({ token, new_password: password })) setDone(true);
          }}
        >
          <ErrorNote error={action.error} />
          <Field label="New password" htmlFor="pw" hint="At least 12 characters">
            <PasswordInput id="pw" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus />
          </Field>
          <Button type="submit" variant="primary" busy={action.pending} disabled={!token || password.length < 12}>
            Set password
          </Button>
        </form>
      )}
    </AuthLayout>
  );
}

export function ChangePasswordPage() {
  const { me, refresh } = useAuth();
  const navigate = useNavigate();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const action = useAction((body: { current_password: string; new_password: string }) =>
    auth.changePassword(body).then(() => true),
  );
  const forced = me?.user.must_change_password;
  return (
    <AuthLayout
      title={forced ? "Set your own password" : "Change password"}
      subtitle={forced ? "Your admin gave you a temporary password. Choose your own to continue." : undefined}
      footer={forced ? undefined : <Link to="/">Back</Link>}
    >
      <form
        className="auth-form"
        onSubmit={async (e) => {
          e.preventDefault();
          if (await action.run({ current_password: current, new_password: next })) {
            await refresh();
            navigate("/", { replace: true });
          }
        }}
      >
        <ErrorNote error={action.error} />
        <Field label={forced ? "Temporary password" : "Current password"} htmlFor="cur">
          <PasswordInput id="cur" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} autoFocus />
        </Field>
        <Field label="New password" htmlFor="new" hint="At least 12 characters, not containing your username">
          <PasswordInput id="new" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
        </Field>
        <Button type="submit" variant="primary" busy={action.pending} disabled={!current || next.length < 12}>
          Save password
        </Button>
      </form>
    </AuthLayout>
  );
}

// ---------------------------------------------------------------- invitations

export function AcceptInvitePage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const { adopt } = useAuth();
  const navigate = useNavigate();
  const [preview, setPreview] = useState<InvitePreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [form, setForm] = useState({ full_name: "", username: "", password: "" });
  const accept = useAction(auth.acceptInvite);

  useEffect(() => {
    auth
      .previewInvite(token)
      .then(setPreview)
      .catch((e: unknown) => setPreviewError(e instanceof ApiError ? e.message : "This invitation link is invalid."));
  }, [token]);

  if (previewError) {
    return (
      <AuthLayout title="Invitation unavailable" footer={<Link to="/login">Go to sign in</Link>}>
        <Notice tone="warning">{previewError}</Notice>
      </AuthLayout>
    );
  }
  if (!preview) return <AuthLayout title="Checking your invitation">{null}</AuthLayout>;

  const err = accept.error;
  return (
    <AuthLayout
      title={`Join ${preview.tenant.name}`}
      subtitle={
        <>
          Tenant ID <span className="tenant-code">{preview.tenant.tenant_id}</span> · you'll join as {preview.role}
        </>
      }
    >
      <form
        className="auth-form"
        onSubmit={async (e) => {
          e.preventDefault();
          const session = await accept.run({ token, ...form });
          if (session) {
            try {
              localStorage.setItem(REMEMBER_KEY, session.tenant.tenant_id);
            } catch {
              // storage unavailable
            }
            adopt(session);
            navigate("/", { replace: true });
          }
        }}
      >
        {err && !err.fields.length && <ErrorNote error={err} />}
        <Field label="Email" htmlFor="email">
          <TextInput id="email" value={preview.email} disabled />
        </Field>
        <Field label="Your full name" htmlFor="name" error={err?.fieldError("full_name")}>
          <TextInput id="name" value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} autoFocus />
        </Field>
        <Field label="Choose a username" htmlFor="uname" error={err?.fieldError("username") ?? (err?.code === "username_taken" ? err.message : undefined)}>
          <TextInput id="uname" autoComplete="username" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
        </Field>
        <Field label="Choose a password" htmlFor="pw" hint="At least 12 characters" error={err?.code === "weak_password" ? err.message : undefined}>
          <PasswordInput id="pw" autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
        </Field>
        <Button type="submit" variant="primary" busy={accept.pending} disabled={!form.full_name || !form.username || form.password.length < 12}>
          Join
        </Button>
      </form>
    </AuthLayout>
  );
}
