/** Engine-appropriate wording and small helpers shared by the Connect screens and chat. */
import type { SchemaObject } from "./api/types";

export type EngineKey = "sql" | "document" | "rest" | "mcp" | "files";

export interface EngineCopy {
  /** Wizard step 3 label. */
  chooseStep: string;
  /** What the "Choose data" screen offers, e.g. "tables", "tools". */
  objects: string;
  /** Intro above the Choose data tree. */
  chooseIntro: string;
  /** Empty state on the Data tab. */
  empty: string;
  /** Data tab label on the source page. */
  dataTab: string;
}

const COPY: Record<EngineKey, EngineCopy> = {
  sql: {
    chooseStep: "Choose data",
    objects: "tables",
    chooseIntro:
      "Choose the tables the AI may query. Untick columns to hide them (they don't exist as far as the AI is concerned). Descriptions make answers much more accurate.",
    empty: "No tables discovered yet. Test the connection first.",
    dataTab: "Data",
  },
  document: {
    chooseStep: "Choose data",
    objects: "collections",
    chooseIntro:
      "Choose the collections the AI may read. Untick fields to hide them from the AI. Descriptions make answers much more accurate.",
    empty: "No collections discovered yet. Test the connection first.",
    dataTab: "Data",
  },
  rest: {
    chooseStep: "Choose data",
    objects: "repositories & operations",
    chooseIntro:
      "Choose what the AI may read. Where projects or repositories are listed, the AI can only search the ones you select. Then enable the operations it may call: GET operations only read, a POST operation needs your confirmation that it doesn't modify data.",
    empty: "Nothing discovered yet. Test the connection first.",
    dataTab: "Data",
  },
  mcp: {
    chooseStep: "Choose tools",
    objects: "tools",
    chooseIntro:
      "All tools start disabled. Enable only the ones the AI needs. Tools the server doesn't mark read-only need your confirmation that they don't change data.",
    empty: "No tools listed yet. Test the connection first.",
    dataTab: "Tools",
  },
  files: {
    chooseStep: "Choose data",
    objects: "files",
    chooseIntro:
      "Each file (or sheet) is a table. Choose the ones the AI may query and untick columns to hide them. Descriptions make answers much more accurate.",
    empty: "No files uploaded yet. Upload a CSV or Excel file first.",
    dataTab: "Data",
  },
};

export function engineCopy(engine: string | null | undefined): EngineCopy {
  return COPY[(engine ?? "sql") as EngineKey] ?? COPY.sql;
}

/** Placeholder stages shown while a connection test runs (the real ones come from the report). */
export const PENDING_STAGES: Record<string, { key: string; label: string }[]> = {
  sql: [
    { key: "network", label: "Host reachable" },
    { key: "tls", label: "Encrypted connection" },
    { key: "auth", label: "Signed in" },
    { key: "privileges", label: "Read-only access" },
    { key: "metadata", label: "Tables visible" },
  ],
  document: [
    { key: "network", label: "Host reachable" },
    { key: "tls", label: "Encrypted connection" },
    { key: "auth", label: "Signed in" },
    { key: "privileges", label: "Read-only access" },
    { key: "metadata", label: "Collections visible" },
  ],
  rest: [
    { key: "url", label: "Address allowed" },
    { key: "network", label: "Server reachable (TLS)" },
    { key: "auth", label: "Signed in" },
    { key: "privileges", label: "Read-only access" },
    { key: "objects", label: "Data visible" },
  ],
  mcp: [
    { key: "url", label: "URL allowed" },
    { key: "connect", label: "Server reachable" },
    { key: "initialize", label: "MCP session started" },
    { key: "tools", label: "Tools listed" },
  ],
  files: [
    { key: "files", label: "Files uploaded" },
    { key: "readable", label: "Files readable" },
  ],
};

// ---------------------------------------------------------------- auth-dependent fields

const AUTH_SECRETS: Record<string, string[]> = {
  none: [],
  bearer: ["token"],
  basic: ["username", "password"],
  api_key_header: ["api_key"],
  api_key_query: ["api_key"],
  header: ["token"],
};
const AUTH_CONFIG: Record<string, string[]> = {
  api_key_header: ["api_key_name"],
  api_key_query: ["api_key_name"],
  header: ["header_name"],
};
const AUTH_DEPENDENT_SECRETS = ["token", "username", "password", "api_key"];
const AUTH_DEPENDENT_CONFIG = ["api_key_name", "header_name"];

/**
 * Fields that don't apply to the chosen `auth_type` (Custom REST / Custom MCP), so the form can hide them.
 * Presets without an auth_type choice hide nothing.
 */
export function authHiddenFields(config: Record<string, unknown>): { config: Set<string>; secret: Set<string> } {
  const t = config.auth_type;
  if (typeof t !== "string" || !(t in AUTH_SECRETS)) return { config: new Set(), secret: new Set() };
  const wantSecret = new Set(AUTH_SECRETS[t]);
  const wantConfig = new Set(AUTH_CONFIG[t] ?? []);
  return {
    secret: new Set(AUTH_DEPENDENT_SECRETS.filter((k) => !wantSecret.has(k))),
    config: new Set(AUTH_DEPENDENT_CONFIG.filter((k) => !wantConfig.has(k))),
  };
}

export function omitKeys(values: Record<string, unknown>, keys: ReadonlySet<string>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(values).filter(([k]) => !keys.has(k)));
}

// ---------------------------------------------------------------- schema objects

export const TABULAR_KINDS = new Set(["table", "view", "collection"]);

export function isTabular(o: Pick<SchemaObject, "kind">): boolean {
  return TABULAR_KINDS.has(o.kind);
}

function rec(v: unknown): Record<string, unknown> {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

/** HTTP method + path of a REST operation (details.request.{method,path}, or flat). */
export function operationRequest(o: Pick<SchemaObject, "details">): { method: string | null; path: string | null } {
  const d = rec(o.details);
  const r = rec(d.request);
  const method = (typeof r.method === "string" ? r.method : typeof d.method === "string" ? d.method : null)?.toUpperCase() ?? null;
  const path = typeof r.path === "string" ? r.path : typeof d.path === "string" ? d.path : null;
  return { method, path };
}

/** Input parameters of an operation / tool, as JSON Schema (shown verbatim to the admin). */
export function inputSchema(o: Pick<SchemaObject, "details">): unknown {
  const d = rec(o.details);
  return d.input_schema ?? d.params ?? null;
}

export function annotations(o: Pick<SchemaObject, "details">): Record<string, unknown> {
  return rec(rec(o.details).annotations);
}

export function isReadOnlyTool(o: Pick<SchemaObject, "kind" | "details">): boolean {
  return o.kind === "tool" && annotations(o).readOnlyHint === true;
}

/** The admin must tick "This doesn't modify data" before saving this object as exposed. */
export function needsConfirmation(o: Pick<SchemaObject, "requires_confirmation" | "confirmed" | "needs_review">): boolean {
  // needs_review: any drift-gated object must be re-approved with confirm: true.
  return o.needs_review || (o.requires_confirmation && !o.confirmed);
}

function pluralize(word: string): string {
  const w = word.trim();
  if (!w) return "Projects";
  const cap = w[0]!.toUpperCase() + w.slice(1);
  if (/[^aeiou]y$/i.test(cap)) return `${cap.slice(0, -1)}ies`;
  if (/s$/i.test(cap)) return cap;
  return `${cap}s`;
}

/** Section title for a group of objects of one kind ("Repositories", "Operations", "Tools"...). */
export function kindTitle(kind: string, sample?: Pick<SchemaObject, "details">): string {
  switch (kind) {
    case "project": {
      const scope = rec(sample?.details).scope;
      return pluralize(typeof scope === "string" ? scope : "project");
    }
    case "operation":
      return "Operations";
    case "tool":
      return "Tools";
    case "collection":
      return "Collections";
    default:
      return "Tables";
  }
}

// ---------------------------------------------------------------- executed queries (chat)

export type QueryKind = "sql" | "request";

const HTTP_START = /^\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(\/|https?:\/\/)/i;
const SQL_START =
  /^\s*(\(\s*)*(select|with|values|show|describe|explain|insert|update|delete|merge|create|alter|drop|truncate|grant|revoke|call|exec|set|copy)\b/i;

/**
 * "sql" for SQL statements (also blocked writes, so the label stays honest); anything else is a request:
 * HTTP calls (`GET /repos/...`), MCP `tools/call name {...}`, Mongo `db.orders.aggregate([...])`.
 */
export function queryKind(query: string | null | undefined): QueryKind {
  if (!query || HTTP_START.test(query)) return "request";
  return SQL_START.test(query) ? "sql" : "request";
}

export function queryLabel(queries: (string | null | undefined)[]): string {
  const kinds = new Set(queries.map(queryKind));
  if (kinds.size === 1) return kinds.has("sql") ? "SQL" : "Request";
  return "Query";
}
