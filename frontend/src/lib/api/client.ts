/** Small typed fetch client. Same-origin cookies; CSRF double-submit; one shared refresh. */

export const API_BASE = "/api/v1";

export interface FieldError {
  loc: string[];
  message: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly fields: FieldError[];

  constructor(status: number, code: string, message: string, fields: FieldError[] = []) {
    super(message);
    this.status = status;
    this.code = code;
    this.fields = fields;
  }

  /** Error message for a form field, matched by the tail of its location. */
  fieldError(...path: string[]): string | undefined {
    const want = path.join(".");
    return this.fields.find((f) => f.loc.join(".").endsWith(want))?.message;
  }
}

export function readCookie(name: string): string | null {
  const match = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : null;
}

interface Options {
  /** Cookie holding the CSRF token for this API realm. */
  csrfCookie?: string;
  /** Try POST /auth/refresh once on 401. */
  refresh?: boolean;
  signal?: AbortSignal;
  accept?: string;
}

let refreshing: Promise<boolean> | null = null;

async function refreshSession(): Promise<boolean> {
  refreshing ??= fetch(`${API_BASE}/auth/refresh`, { method: "POST", credentials: "same-origin" })
    .then((r) => r.ok)
    .catch(() => false)
    .finally(() => {
      setTimeout(() => (refreshing = null), 0);
    });
  return refreshing;
}

export async function parseError(res: Response): Promise<ApiError> {
  try {
    const body = (await res.json()) as { error?: { code?: string; message?: string; fields?: FieldError[] } };
    const e = body.error ?? {};
    return new ApiError(res.status, e.code ?? "http_error", e.message ?? res.statusText, e.fields ?? []);
  } catch {
    return new ApiError(res.status, "http_error", res.statusText || "Request failed");
  }
}

export async function rawRequest(method: string, path: string, body?: unknown, opts: Options = {}): Promise<Response> {
  const headers: Record<string, string> = { Accept: opts.accept ?? "application/json" };
  // FormData (file uploads): the browser sets multipart Content-Type with its boundary.
  const isForm = typeof FormData !== "undefined" && body instanceof FormData;
  if (body !== undefined && !isForm) headers["Content-Type"] = "application/json";
  if (method !== "GET" && method !== "HEAD") {
    const token = readCookie(opts.csrfCookie ?? "persyst_csrf");
    if (token) headers["X-CSRF-Token"] = token;
  }
  const init: RequestInit = {
    method,
    headers,
    credentials: "same-origin",
    body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
    signal: opts.signal,
  };
  let res = await fetch(`${API_BASE}${path}`, init);
  if (res.status === 401 && opts.refresh !== false && !path.startsWith("/auth/")) {
    if (await refreshSession()) {
      // The CSRF cookie rotates on refresh: re-read it.
      const token = readCookie(opts.csrfCookie ?? "persyst_csrf");
      if (token && method !== "GET") headers["X-CSRF-Token"] = token;
      res = await fetch(`${API_BASE}${path}`, { ...init, headers });
    }
  }
  return res;
}

export async function request<T>(method: string, path: string, body?: unknown, opts: Options = {}): Promise<T> {
  const res = await rawRequest(method, path, body, opts);
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const http = {
  get: <T>(path: string, opts?: Options) => request<T>("GET", path, undefined, opts),
  post: <T>(path: string, body?: unknown, opts?: Options) => request<T>("POST", path, body ?? {}, opts),
  put: <T>(path: string, body: unknown, opts?: Options) => request<T>("PUT", path, body, opts),
  patch: <T>(path: string, body: unknown, opts?: Options) => request<T>("PATCH", path, body, opts),
  del: <T = void>(path: string, opts?: Options) => request<T>("DELETE", path, undefined, opts),
};
