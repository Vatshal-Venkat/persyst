/** Renders a connector's config/secret form from the backend's JSON Schema. */
import { useState } from "react";

import type { ApiError } from "../lib/api/client";
import type { JsonSchema, JsonSchemaProp } from "../lib/api/types";
import { IconChevron } from "./icons";
import { Checkbox, Field, Select, TextArea, TextButton, TextInput } from "./ui/ui";

const GROUP_ORDER = ["connection", "credentials", "", "operations", "advanced"];
const GROUP_TITLE: Record<string, string> = { operations: "Operations" };

type Defs = Record<string, JsonSchemaProp> | undefined;

// ---------------------------------------------------------------- schema helpers

function isNullable(prop: JsonSchemaProp): boolean {
  return !!prop.anyOf?.some((b) => b.type === "null");
}

/** Resolve `$ref` and collapse Pydantic's anyOf [X, null] into X, keeping the outer title/default/ui. */
export function resolveProp(prop: JsonSchemaProp, defs: Defs): JsonSchemaProp {
  let p = prop;
  if (p.$ref) {
    const name = p.$ref.split("/").pop() ?? "";
    const { $ref: _ref, ...rest } = p;
    p = { ...(defs?.[name] ?? {}), ...rest };
  }
  if (p.anyOf) {
    const branch = p.anyOf.find((b) => b.type !== "null") ?? {};
    const { anyOf: _any, ...rest } = p;
    p = { ...resolveProp(branch, defs), ...rest };
  }
  return p;
}

function widgetOf(p: JsonSchemaProp): string {
  if (p.ui?.widget) return p.ui.widget;
  if (p.enum) return "select";
  if (p.type === "boolean") return "checkbox";
  if (p.type === "array") return p.items?.type === "object" || p.items?.$ref ? "endpoints" : "tags";
  if (p.type === "object") return "keyvalue";
  return "text";
}

/** Shown as dots. Only an explicit password widget, or a plain (non-anyOf) password field. */
function isMasked(raw: JsonSchemaProp): boolean {
  if (raw.ui?.widget) return raw.ui.widget === "password";
  return raw.format === "password" || raw.writeOnly === true;
}

/** Write-only: never shown again, so blank means "unchanged" when editing. */
function isSecret(p: JsonSchemaProp): boolean {
  return p.format === "password" || p.writeOnly === true || p.ui?.widget === "password";
}

function emptyFor(p: JsonSchemaProp): unknown {
  if (p.default !== undefined && p.default !== null) return p.default;
  if (p.type === "array") return [];
  if (p.type === "object") return {};
  if (p.type === "boolean") return false;
  return "";
}

export function initialValues(schema: JsonSchema | null | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [name, raw] of Object.entries(schema?.properties ?? {})) {
    out[name] = emptyFor(resolveProp(raw, schema?.$defs));
  }
  return out;
}

function coerceProp(raw: JsonSchemaProp, value: unknown, isRequired: boolean, defs: Defs): { keep: boolean; value?: unknown } {
  const p = resolveProp(raw, defs);
  const blank = value === "" || value === undefined || value === null;
  if (p.type === "integer" || p.type === "number") {
    if (blank) return isRequired ? { keep: true, value } : { keep: false };
    const n = Number(value);
    return { keep: true, value: Number.isFinite(n) ? n : value };
  }
  if (p.type === "boolean") return { keep: true, value: value === true || value === "true" };
  if (p.type === "array") {
    const list = Array.isArray(value) ? value : [];
    const item = p.items ? resolveProp(p.items, defs) : undefined;
    const coerced =
      item?.type === "object" && item.properties
        ? list.map((v) => coerceValues({ properties: item.properties, required: item.required, $defs: defs }, (v ?? {}) as Record<string, unknown>))
        : list;
    // `list | None` fields: an empty list means "not set".
    if (!coerced.length && isNullable(raw) && !isRequired) return { keep: false };
    return { keep: true, value: coerced };
  }
  if (p.type === "object") {
    const obj = value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
    return { keep: true, value: Object.fromEntries(Object.entries(obj).filter(([k]) => k.trim())) };
  }
  if (!blank) return { keep: true, value };
  return isRequired ? { keep: true, value: "" } : { keep: false };
}

/** Coerce form strings into the schema's types; drop empty optional values. */
export function coerceValues(schema: JsonSchema | null | undefined, values: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const required = new Set(schema?.required ?? []);
  for (const [name, raw] of Object.entries(schema?.properties ?? {})) {
    const r = coerceProp(raw, values[name], required.has(name), schema?.$defs);
    if (r.keep) out[name] = r.value;
  }
  return out;
}

function patternError(p: JsonSchemaProp, value: unknown): string | undefined {
  if (!p.pattern || typeof value !== "string" || !value) return undefined;
  try {
    return new RegExp(p.pattern).test(value) ? undefined : "This doesn't look right. Check the format.";
  } catch {
    return undefined;
  }
}

// ---------------------------------------------------------------- widgets

/** Comma-separated list. Keeps the raw text so typing "a, " doesn't lose the comma. */
function ListInput({ id, value, onChange, placeholder }: { id?: string; value: string[]; onChange: (v: string[]) => void; placeholder?: string }) {
  const [text, setText] = useState(() => value.join(", "));
  return (
    <TextInput
      id={id}
      value={text}
      placeholder={placeholder ?? "comma, separated"}
      onChange={(e) => {
        setText(e.target.value);
        onChange(
          e.target.value
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
        );
      }}
    />
  );
}

/** Object of string → string (e.g. static headers). Rows keep blank keys while typing. */
export function KeyValueInput({
  id,
  value,
  onChange,
  keyLabel = "Name",
  valueLabel = "Value",
}: {
  id: string;
  value: Record<string, string>;
  onChange: (v: Record<string, string>) => void;
  keyLabel?: string;
  valueLabel?: string;
}) {
  const [rows, setRows] = useState<[string, string][]>(() => Object.entries(value ?? {}));
  const emit = (next: [string, string][]) => {
    setRows(next);
    onChange(Object.fromEntries(next.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), v])));
  };
  return (
    <div className="kv-input" id={id}>
      {rows.map(([k, v], i) => (
        <div key={i} className="kv-input-row">
          <TextInput mono aria-label={`${keyLabel} ${i + 1}`} placeholder={keyLabel} value={k} spellCheck={false} onChange={(e) => emit(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
          <TextInput aria-label={`${valueLabel} ${i + 1}`} placeholder={valueLabel} value={v} spellCheck={false} onChange={(e) => emit(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
          <TextButton onClick={() => emit(rows.filter((_, j) => j !== i))} aria-label={`Remove ${k || `row ${i + 1}`}`}>
            Remove
          </TextButton>
        </div>
      ))}
      <div>
        <TextButton onClick={() => setRows([...rows, ["", ""]])}>+ Add</TextButton>
      </div>
    </div>
  );
}

interface EndpointParamValue {
  name: string;
  location: string;
  type: string;
  required: boolean;
  description: string;
  enum: string[];
}
interface EndpointValue {
  name: string;
  method: string;
  path: string;
  description: string;
  params: EndpointParamValue[];
  items_path: string;
}

function asEndpoint(v: unknown): EndpointValue {
  const o = (v ?? {}) as Partial<EndpointValue>;
  return {
    name: o.name ?? "",
    method: o.method ?? "GET",
    path: o.path ?? "",
    description: o.description ?? "",
    items_path: o.items_path ?? "",
    params: (o.params ?? []).map((p) => ({
      name: p.name ?? "",
      location: p.location ?? "query",
      type: p.type ?? "string",
      required: !!p.required,
      description: p.description ?? "",
      enum: p.enum ?? [],
    })),
  };
}

/** Manual REST endpoint builder (Custom REST `endpoints`). Labels/enums come from the schema's $defs. */
export function EndpointsInput({
  id,
  prop,
  defs,
  value,
  onChange,
  fieldError,
}: {
  id: string;
  prop: JsonSchemaProp;
  defs: Defs;
  value: unknown[];
  onChange: (v: EndpointValue[]) => void;
  fieldError: (...path: string[]) => string | undefined;
}) {
  const ep = prop.items ? resolveProp(prop.items, defs) : {};
  const epProps = ep.properties ?? {};
  const paramSchema = epProps.params?.items ? resolveProp(epProps.params.items, defs) : {};
  const pp = paramSchema.properties ?? {};
  const t = (s: JsonSchemaProp | undefined, fallback: string) => (s ? resolveProp(s, defs).title : undefined) ?? fallback;
  const enumOf = (s: JsonSchemaProp | undefined, fallback: string[]) => (s ? resolveProp(s, defs).enum : undefined) ?? fallback;
  const list = value.map(asEndpoint);
  const set = (i: number, patch: Partial<EndpointValue>) => onChange(list.map((e, j) => (j === i ? { ...e, ...patch } : e)));
  const setParam = (i: number, k: number, patch: Partial<EndpointParamValue>) =>
    set(i, { params: list[i]!.params.map((p, j) => (j === k ? { ...p, ...patch } : p)) });

  return (
    <div className="endpoints" id={id}>
      {list.map((e, i) => {
        const fid = `${id}-${i}`;
        return (
          <fieldset key={i} className="endpoint">
            <legend className="micro">
              Endpoint {String(i + 1).padStart(2, "0")}
              {e.name ? ` · ${e.name}` : ""}
            </legend>
            <div className="endpoint-grid">
              <Field label={t(epProps.name, "Tool name")} htmlFor={`${fid}-name`} required hint={epProps.name?.description} error={fieldError(String(i), "name")}>
                <TextInput id={`${fid}-name`} mono spellCheck={false} placeholder={epProps.name?.ui?.placeholder} value={e.name} onChange={(ev) => set(i, { name: ev.target.value })} />
              </Field>
              <Field label={t(epProps.method, "Method")} htmlFor={`${fid}-method`} hint={e.method === "POST" ? epProps.method?.description : undefined} error={fieldError(String(i), "method")}>
                <Select id={`${fid}-method`} value={e.method} onChange={(ev) => set(i, { method: ev.target.value })}>
                  {enumOf(epProps.method, ["GET", "POST"]).map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              </Field>
              <div className="span-2">
                <Field label={t(epProps.path, "Path")} htmlFor={`${fid}-path`} required error={fieldError(String(i), "path")}>
                  <TextInput id={`${fid}-path`} mono spellCheck={false} placeholder={epProps.path?.ui?.placeholder} value={e.path} onChange={(ev) => set(i, { path: ev.target.value })} />
                </Field>
              </div>
              <div className="span-2">
                <Field label={t(epProps.description, "What it returns")} htmlFor={`${fid}-desc`} error={fieldError(String(i), "description")}>
                  <TextInput id={`${fid}-desc`} value={e.description} onChange={(ev) => set(i, { description: ev.target.value })} />
                </Field>
              </div>
              <div className="span-2">
                <Field label={t(epProps.items_path, "Result list path")} htmlFor={`${fid}-items`} hint={resolveProp(epProps.items_path ?? {}, defs).description} error={fieldError(String(i), "items_path")}>
                  <TextInput id={`${fid}-items`} mono spellCheck={false} placeholder="data.items" value={e.items_path} onChange={(ev) => set(i, { items_path: ev.target.value })} />
                </Field>
              </div>
            </div>

            <div className="endpoint-params">
              <div className="section-title">{t(epProps.params, "Parameters")}</div>
              {e.params.map((p, k) => {
                const pid = `${fid}-p${k}`;
                return (
                  <div key={k} className="endpoint-param">
                    <Field label={t(pp.name, "Name")} htmlFor={`${pid}-name`} required error={fieldError(String(i), "params", String(k), "name")}>
                      <TextInput id={`${pid}-name`} mono spellCheck={false} value={p.name} onChange={(ev) => setParam(i, k, { name: ev.target.value })} />
                    </Field>
                    <Field label={t(pp.location, "In")} htmlFor={`${pid}-in`}>
                      <Select id={`${pid}-in`} value={p.location} onChange={(ev) => setParam(i, k, { location: ev.target.value })}>
                        {enumOf(pp.location, ["path", "query"]).map((m) => (
                          <option key={m} value={m}>
                            {m}
                          </option>
                        ))}
                      </Select>
                    </Field>
                    <Field label={t(pp.type, "Type")} htmlFor={`${pid}-type`}>
                      <Select id={`${pid}-type`} value={p.type} onChange={(ev) => setParam(i, k, { type: ev.target.value })}>
                        {enumOf(pp.type, ["string", "integer", "number", "boolean"]).map((m) => (
                          <option key={m} value={m}>
                            {m}
                          </option>
                        ))}
                      </Select>
                    </Field>
                    <div className="endpoint-param-req">
                      <Checkbox checked={p.required} onChange={(v) => setParam(i, k, { required: v })} label={t(pp.required, "Required")} />
                    </div>
                    <div className="span-all">
                      <Field label={t(pp.enum, "Allowed values")} htmlFor={`${pid}-enum`} hint="Optional, comma separated.">
                        <ListInput id={`${pid}-enum`} value={p.enum} onChange={(v) => setParam(i, k, { enum: v })} placeholder="open, closed" />
                      </Field>
                    </div>
                    <div className="span-all">
                      <Field label={t(pp.description, "Description")} htmlFor={`${pid}-desc`}>
                        <TextInput id={`${pid}-desc`} value={p.description} onChange={(ev) => setParam(i, k, { description: ev.target.value })} />
                      </Field>
                    </div>
                    <div className="span-all">
                      <TextButton onClick={() => set(i, { params: e.params.filter((_, j) => j !== k) })}>Remove parameter</TextButton>
                    </div>
                  </div>
                );
              })}
              <TextButton
                onClick={() => set(i, { params: [...e.params, { name: "", location: "query", type: "string", required: false, description: "", enum: [] }] })}
              >
                + Add parameter
              </TextButton>
            </div>
            <div className="endpoint-foot">
              <TextButton onClick={() => onChange(list.filter((_, j) => j !== i))}>Remove endpoint</TextButton>
            </div>
          </fieldset>
        );
      })}
      <div>
        <TextButton
          onClick={() => onChange([...list, { name: "", method: "GET", path: "", description: "", params: [], items_path: "" }])}
          disabled={prop.maxItems !== undefined && list.length >= prop.maxItems}
        >
          + Add endpoint
        </TextButton>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- form

export function SchemaForm({
  schema,
  values,
  onChange,
  error,
  errorPrefix,
  idPrefix,
  keepSecrets = false,
  hidden,
}: {
  schema: JsonSchema | null | undefined;
  values: Record<string, unknown>;
  onChange: (values: Record<string, unknown>) => void;
  error?: ApiError;
  errorPrefix: string;
  idPrefix: string;
  /** Editing an existing source: blank secret fields mean "keep the current value". */
  keepSecrets?: boolean;
  /** Field names not relevant right now (e.g. API key name when auth is a bearer token). */
  hidden?: ReadonlySet<string>;
}) {
  const [advanced, setAdvanced] = useState(false);
  const defs = schema?.$defs;
  const props = Object.entries(schema?.properties ?? {}).filter(([name]) => !hidden?.has(name));
  const required = new Set(schema?.required ?? []);
  const groups = new Map<string, [string, JsonSchemaProp][]>();
  for (const entry of props) {
    const g = entry[1].ui?.group ?? "";
    groups.set(g, [...(groups.get(g) ?? []), entry]);
  }
  if (!props.length) return null;
  const set = (name: string, v: unknown) => onChange({ ...values, [name]: v });

  const renderField = ([name, raw]: [string, JsonSchemaProp]) => {
    const p = resolveProp(raw, defs);
    const id = `${idPrefix}-${name}`;
    const label = p.title ?? name;
    const value = values[name];
    const widget = widgetOf(p);
    const err = error?.fieldError(errorPrefix, name) ?? patternError(p, value);
    const masked = isMasked(raw);
    const secret = isSecret(p);
    let input;
    let wide = false;
    switch (widget) {
      case "select":
        input = (
          <Select id={id} value={String(value ?? "")} onChange={(e) => set(name, e.target.value)}>
            {!required.has(name) && p.default === undefined && <option value="">—</option>}
            {(p.enum ?? []).map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </Select>
        );
        break;
      case "checkbox":
      case "boolean":
        return (
          <div key={name} className="field">
            <Checkbox checked={value === true} onChange={(v) => set(name, v)} label={label} />
            {err ? <div className="field-msg" role="alert">{err}</div> : p.description ? <div className="field-hint">{p.description}</div> : null}
          </div>
        );
      case "tags":
        input = <ListInput id={id} value={Array.isArray(value) ? (value as string[]) : []} onChange={(v) => set(name, v)} placeholder={p.ui?.placeholder} />;
        break;
      case "code":
        wide = true;
        input = (
          <TextArea
            id={id}
            className="mono code-input"
            rows={8}
            spellCheck={false}
            autoComplete="off"
            placeholder={p.ui?.placeholder}
            value={typeof value === "string" ? value : ""}
            onChange={(e) => set(name, e.target.value)}
          />
        );
        break;
      case "keyvalue":
        wide = true;
        input = (
          <KeyValueInput
            id={id}
            value={(value && typeof value === "object" ? value : {}) as Record<string, string>}
            onChange={(v) => set(name, v)}
            keyLabel={name === "headers" ? "Header" : "Name"}
          />
        );
        break;
      case "endpoints":
        wide = true;
        input = (
          <EndpointsInput
            id={id}
            prop={p}
            defs={defs}
            value={Array.isArray(value) ? value : []}
            onChange={(v) => set(name, v)}
            fieldError={(...path) => error?.fieldError(errorPrefix, name, ...path)}
          />
        );
        break;
      default:
        if (p.type === "integer" || p.type === "number") {
          input = (
            <TextInput
              id={id}
              type="number"
              inputMode="numeric"
              min={p.minimum}
              max={p.maximum}
              placeholder={p.ui?.placeholder}
              value={value === undefined || value === null ? "" : String(value)}
              onChange={(e) => set(name, e.target.value)}
            />
          );
        } else {
          input = (
            <TextInput
              id={id}
              type={masked ? "password" : "text"}
              autoComplete={masked ? "new-password" : "off"}
              spellCheck={false}
              maxLength={p.maxLength}
              placeholder={keepSecrets && secret ? "•••••••• (unchanged)" : p.ui?.placeholder}
              value={typeof value === "string" ? value : ""}
              onChange={(e) => set(name, e.target.value)}
              mono={name === "host" || /url$/.test(name)}
            />
          );
        }
    }
    const field = (
      <Field
        key={name}
        label={label}
        htmlFor={widget === "keyvalue" || widget === "endpoints" ? undefined : id}
        hint={p.description}
        error={err}
        required={required.has(name) && !(keepSecrets && secret)}
      >
        {input}
      </Field>
    );
    return wide ? (
      <div key={name} className="schema-form-wide">
        {field}
      </div>
    ) : (
      field
    );
  };

  const ordered = [...groups.keys()].sort((a, b) => {
    const ia = GROUP_ORDER.indexOf(a);
    const ib = GROUP_ORDER.indexOf(b);
    return (ia === -1 ? 2.5 : ia) - (ib === -1 ? 2.5 : ib);
  });
  return (
    <div className="schema-form">
      {ordered.map((g) =>
        g === "advanced" ? (
          <div key={g} className="schema-form-advanced">
            <TextButton aria-expanded={advanced} onClick={() => setAdvanced((a) => !a)}>
              <span className="micro" style={{ color: "inherit" }}>
                Advanced
              </span>
              <IconChevron width={11} height={11} style={{ transform: advanced ? "rotate(180deg)" : undefined }} />
            </TextButton>
            {advanced && <div className="schema-form-group">{groups.get(g)!.map(renderField)}</div>}
          </div>
        ) : (
          <div key={g || "general"} className="schema-form-section">
            {GROUP_TITLE[g] && <div className="section-title schema-form-title">{GROUP_TITLE[g]}</div>}
            <div className="schema-form-group">{groups.get(g)!.map(renderField)}</div>
          </div>
        ),
      )}
    </div>
  );
}
