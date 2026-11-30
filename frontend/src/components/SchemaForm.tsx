/** Renders a connector's config/secret form from the backend's JSON Schema. */
import { useState } from "react";

import type { ApiError } from "../lib/api/client";
import type { JsonSchema, JsonSchemaProp } from "../lib/api/types";
import { IconChevron } from "./icons";
import { Field, Select, TextButton, TextInput } from "./ui/ui";

const GROUP_ORDER = ["connection", "credentials", "", "advanced"];

export function initialValues(schema: JsonSchema | null | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [name, prop] of Object.entries(schema?.properties ?? {})) {
    if (prop.default !== undefined) out[name] = prop.default;
    else if (prop.type === "array") out[name] = [];
    else out[name] = "";
  }
  return out;
}

/** Coerce form strings into the schema's types; drop empty optional values. */
export function coerceValues(schema: JsonSchema | null | undefined, values: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const required = new Set(schema?.required ?? []);
  for (const [name, prop] of Object.entries(schema?.properties ?? {})) {
    const raw = values[name];
    if (prop.type === "integer" || prop.type === "number") {
      if (raw === "" || raw === undefined || raw === null) {
        if (required.has(name)) out[name] = raw;
        continue;
      }
      const n = Number(raw);
      out[name] = Number.isFinite(n) ? n : raw;
    } else if (prop.type === "array") {
      out[name] = Array.isArray(raw) ? raw : [];
    } else if (raw !== "" && raw !== undefined) {
      out[name] = raw;
    } else if (required.has(name)) {
      out[name] = "";
    }
  }
  return out;
}

/** Comma-separated list. Keeps the raw text so typing "a, " doesn't lose the comma. */
function ListInput({ id, value, onChange }: { id: string; value: string[]; onChange: (v: string[]) => void }) {
  const [text, setText] = useState(() => value.join(", "));
  return (
    <TextInput
      id={id}
      value={text}
      placeholder="comma, separated"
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

function isSecret(prop: JsonSchemaProp): boolean {
  return prop.format === "password" || prop.writeOnly === true || prop.ui?.widget === "password";
}

export function SchemaForm({
  schema,
  values,
  onChange,
  error,
  errorPrefix,
  idPrefix,
  keepSecrets = false,
}: {
  schema: JsonSchema | null | undefined;
  values: Record<string, unknown>;
  onChange: (values: Record<string, unknown>) => void;
  error?: ApiError;
  errorPrefix: string;
  idPrefix: string;
  /** Editing an existing source: blank secret fields mean "keep the current value". */
  keepSecrets?: boolean;
}) {
  const [advanced, setAdvanced] = useState(false);
  const props = Object.entries(schema?.properties ?? {});
  const required = new Set(schema?.required ?? []);
  const groups = new Map<string, [string, JsonSchemaProp][]>();
  for (const entry of props) {
    const g = entry[1].ui?.group ?? "";
    groups.set(g, [...(groups.get(g) ?? []), entry]);
  }
  const set = (name: string, v: unknown) => onChange({ ...values, [name]: v });

  const renderField = ([name, prop]: [string, JsonSchemaProp]) => {
    const id = `${idPrefix}-${name}`;
    const label = prop.title ?? name;
    const err = error?.fieldError(errorPrefix, name);
    const value = values[name];
    let input;
    if (prop.enum) {
      input = (
        <Select id={id} value={String(value ?? "")} onChange={(e) => set(name, e.target.value)}>
          {prop.enum.map((opt) => (
            <option key={opt} value={opt}>
              {opt}
            </option>
          ))}
        </Select>
      );
    } else if (prop.type === "array") {
      input = <ListInput id={id} value={Array.isArray(value) ? (value as string[]) : []} onChange={(v) => set(name, v)} />;
    } else if (prop.type === "integer" || prop.type === "number") {
      input = (
        <TextInput
          id={id}
          type="number"
          inputMode="numeric"
          min={prop.minimum}
          max={prop.maximum}
          value={value === undefined || value === null ? "" : String(value)}
          onChange={(e) => set(name, e.target.value)}
        />
      );
    } else {
      input = (
        <TextInput
          id={id}
          type={isSecret(prop) ? "password" : "text"}
          autoComplete={isSecret(prop) ? "new-password" : "off"}
          spellCheck={false}
          placeholder={keepSecrets && isSecret(prop) ? "•••••••• (unchanged)" : prop.ui?.placeholder}
          value={typeof value === "string" ? value : ""}
          onChange={(e) => set(name, e.target.value)}
          mono={name === "host"}
        />
      );
    }
    return (
      <Field key={name} label={label} htmlFor={id} hint={prop.description} error={err} required={required.has(name) && !(keepSecrets && isSecret(prop))}>
        {input}
      </Field>
    );
  };

  const ordered = [...groups.keys()].sort((a, b) => GROUP_ORDER.indexOf(a) - GROUP_ORDER.indexOf(b));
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
          <div key={g || "general"} className="schema-form-group">
            {groups.get(g)!.map(renderField)}
          </div>
        ),
      )}
    </div>
  );
}
