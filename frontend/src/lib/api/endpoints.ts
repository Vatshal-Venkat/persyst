import { http } from "./client";
import type * as T from "./types";

const enc = encodeURIComponent;

export const auth = {
  me: () => http.get<T.Me>("/me", { refresh: true }),
  register: (body: { company_name: string; full_name: string; email: string; username: string; password: string }) =>
    http.post<T.Session>("/auth/register", body),
  login: (body: { tenant_id: string; username: string; password: string }) => http.post<T.Session>("/auth/login", body),
  logout: () => http.post<void>("/auth/logout"),
  changePassword: (body: { current_password: string; new_password: string }) =>
    http.post<void>("/auth/password/change", body),
  forgotPassword: (body: { tenant_id: string; username_or_email: string }) =>
    http.post<{ detail: string }>("/auth/password/forgot", body),
  resetPassword: (body: { token: string; new_password: string }) => http.post<void>("/auth/password/reset", body),
  forgotTenantId: (body: { email: string }) => http.post<{ detail: string }>("/auth/tenant-id/forgot", body),
  previewInvite: (token: string) => http.get<T.InvitePreview>(`/auth/invitations/${enc(token)}`),
  acceptInvite: (body: { token: string; username: string; full_name: string; password: string }) =>
    http.post<T.Session>("/auth/invitations/accept", body),
};

export const health = {
  ready: () => http.get<T.Health>("/readyz", { refresh: false }),
};

export const users = {
  list: () => http.get<T.User[]>("/users"),
  create: (body: { username: string; email: string; full_name: string; role: "admin" | "member"; temporary_password: string }) =>
    http.post<T.User>("/users", body),
  update: (id: string, body: { role?: "admin" | "member"; status?: "active" | "disabled"; full_name?: string }) =>
    http.patch<T.User>(`/users/${id}`, body),
  remove: (id: string) => http.del(`/users/${id}`),
  invitations: () => http.get<T.Invitation[]>("/users/invitations"),
  invite: (body: { email: string; role: "admin" | "member" }) => http.post<T.Invitation>("/users/invitations", body),
  revokeInvite: (id: string) => http.del(`/users/invitations/${id}`),
};

export const audit = {
  list: (limit = 100) => http.get<T.AuditEvent[]>(`/audit-events?limit=${limit}`),
};

export const tenant = {
  update: (name: string) => http.patch<T.Tenant>("/tenant", { name }),
};

export const catalog = {
  get: () => http.get<T.Catalog>("/catalog"),
};

export const sources = {
  list: () => http.get<T.SourceSummary[]>("/sources"),
  get: (id: string) => http.get<T.Source>(`/sources/${id}`),
  create: (body: {
    preset_id: string;
    name: string;
    description?: string | null;
    profile?: string | null;
    config: Record<string, unknown>;
    secret: Record<string, unknown>;
  }) => http.post<T.Source>("/sources", body),
  update: (id: string, body: { name?: string; description?: string | null; config?: Record<string, unknown> }) =>
    http.patch<T.Source>(`/sources/${id}`, body),
  replaceSecret: (id: string, secret: Record<string, unknown>) => http.put<T.Source>(`/sources/${id}/secret`, { secret }),
  test: (id: string) => http.post<T.TestResult>(`/sources/${id}/test`),
  schema: (id: string) => http.get<T.Schema>(`/sources/${id}/schema`),
  refreshSchema: (id: string) => http.post<T.Schema>(`/sources/${id}/schema/refresh`),
  setExposure: (id: string, body: T.ExposureIn) => http.put<T.Schema>(`/sources/${id}/exposure`, body),
  access: (id: string) => http.get<T.Access>(`/sources/${id}/access`),
  setAccess: (id: string, body: { scope: "all" | "users"; user_ids: string[] }) =>
    http.put<T.Access>(`/sources/${id}/access`, body),
  disable: (id: string) => http.post<T.Source>(`/sources/${id}/disable`),
  enable: (id: string) => http.post<T.Source>(`/sources/${id}/enable`),
  remove: (id: string) => http.del(`/sources/${id}`),
};

/** Uploaded tables of a CSV / Excel source (engine "files"). */
export const files = {
  list: (sourceId: string) => http.get<T.SourceFile[]>(`/sources/${sourceId}/files`),
  upload: (sourceId: string, file: File) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return http.post<T.SourceFile[]>(`/sources/${sourceId}/files`, form);
  },
  remove: (sourceId: string, fileId: string) => http.del(`/sources/${sourceId}/files/${fileId}`),
};

export const requests = {
  list: () => http.get<T.ConnectorRequest[]>("/connector-requests"),
  create: (body: { tool_name: string; docs_url?: string | null; use_case?: string | null; urgency: "low" | "normal" | "high"; using_workaround: boolean }) =>
    http.post<T.ConnectorRequest>("/connector-requests", body),
};

export const notifications = {
  list: () => http.get<T.Notifications>("/notifications"),
  read: (id: string) => http.post<void>(`/notifications/${id}/read`),
  readAll: () => http.post<void>("/notifications/read-all"),
};

export const chat = {
  conversations: () => http.get<T.Conversation[]>("/conversations"),
  create: () => http.post<T.Conversation>("/conversations", {}),
  update: (id: string, body: { title?: string; archived?: boolean }) => http.patch<T.Conversation>(`/conversations/${id}`, body),
  remove: (id: string) => http.del(`/conversations/${id}`),
  /** Light overview: answers and queries, no result rows (tables load on demand). */
  messages: (id: string) => http.get<T.ChatMessageOut[]>(`/conversations/${id}/messages?rows=false`),
  rows: (executionId: string, offset: number, limit = 100) =>
    http.get<T.Rows>(`/tool-executions/${executionId}/rows?offset=${offset}&limit=${limit}`),
  csvUrl: (executionId: string) => `/api/v1/tool-executions/${executionId}/export.csv`,
  usage: () => http.get<T.Usage>("/usage"),
};

const P = { csrfCookie: "persyst_platform_csrf", refresh: false } as const;
export const platform = {
  login: (body: { email: string; password: string }) => http.post<T.PlatformSession>("/platform/auth/login", body, P),
  logout: () => http.post<void>("/platform/auth/logout", {}, P),
  me: () => http.get<T.PlatformAdmin>("/platform/me", P),
  tenants: () => http.get<T.PlatformTenant[]>("/platform/tenants", P),
  suspend: (id: string) => http.post<void>(`/platform/tenants/${id}/suspend`, {}, P),
  reactivate: (id: string) => http.post<void>(`/platform/tenants/${id}/reactivate`, {}, P),
  groups: () => http.get<T.RequestGroup[]>("/platform/connector-requests", P),
  group: (key: string) => http.get<T.RequestGroupDetail>(`/platform/connector-requests/${enc(key)}`, P),
  updateGroup: (key: string, body: { status?: string; decline_reason?: string | null; preset_id?: string | null; internal_notes?: string | null }) =>
    http.patch<T.RequestGroupDetail>(`/platform/connector-requests/${enc(key)}`, body, P),
};
