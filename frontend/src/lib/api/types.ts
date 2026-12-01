/** Friendly aliases over the generated OpenAPI types (src/lib/api/schema.d.ts). */
import type { components } from "./schema";

type S = components["schemas"];

export type User = S["UserOut"];
export type Tenant = S["TenantOut"];
export type Me = S["MeOut"];
export type Session = S["SessionOut"];
export type Invitation = S["InvitationOut"];
export type InvitePreview = S["InvitePreviewOut"];
export type AuditEvent = S["AuditEventOut"];

export type CatalogEntry = S["CatalogEntry"];
export type Catalog = S["CatalogOut"];
export type SourceSummary = S["SourceSummaryOut"];
export type Source = S["SourceOut"];
export type TestReport = S["TestReport"];
export type TestStage = S["TestStage"];
export type TestResult = S["TestResultOut"];
export type Schema = S["SchemaOut"];
export type SchemaObject = S["SchemaObjectOut"];
export type SchemaColumn = S["ColumnOut"];
export type ExposureIn = S["ExposureIn"];
export type ExposureItem = S["ExposureItemIn"];
export type Access = S["AccessOut"];
export type SourceFile = S["FileOut"];

export type ConnectorRequest = S["RequestOut"];
export type Notifications = S["NotificationsOut"];
export type NotificationItem = S["NotificationOut"];

export type Conversation = S["ConversationOut"];
export type ChatMessageOut = S["MessageOut"];
export type Execution = S["ExecutionOut"];
export type Rows = S["RowsOut"];
export type Usage = S["UsageOut"];
export type Health = S["Health"];

export type PlatformAdmin = S["PlatformAdminOut"];
export type PlatformSession = S["PlatformSessionOut"];
export type PlatformTenant = S["PlatformTenantOut"];
export type RequestGroup = S["RequestGroupOut"];
export type RequestGroupDetail = S["RequestGroupDetailOut"];

/** JSON Schema subset used by connector forms (from Pydantic). */
export interface JsonSchemaProp {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: string[];
  format?: string;
  pattern?: string;
  writeOnly?: boolean;
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
  maxItems?: number;
  /** Pydantic renders `X | None` as anyOf [X, null]. */
  anyOf?: JsonSchemaProp[];
  $ref?: string;
  items?: JsonSchemaProp;
  properties?: Record<string, JsonSchemaProp>;
  required?: string[];
  additionalProperties?: boolean | JsonSchemaProp;
  ui?: { group?: string; widget?: string; placeholder?: string };
}
export interface JsonSchema {
  type?: string;
  title?: string;
  description?: string;
  properties?: Record<string, JsonSchemaProp>;
  required?: string[];
  $defs?: Record<string, JsonSchemaProp>;
}
