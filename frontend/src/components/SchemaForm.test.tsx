import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api/client";
import type { JsonSchema } from "../lib/api/types";
import { coerceValues, initialValues, SchemaForm } from "./SchemaForm";

const schema: JsonSchema = {
  type: "object",
  required: ["host", "database"],
  properties: {
    host: { type: "string", title: "Host", ui: { group: "connection", placeholder: "db.example.com" } },
    port: { type: "integer", title: "Port", default: 5432, ui: { group: "connection" } },
    database: { type: "string", title: "Database", ui: { group: "connection" } },
    sslmode: { type: "string", title: "SSL mode", enum: ["disable", "require", "verify-full"], default: "require", ui: { group: "advanced" } },
    schemas: { type: "array", title: "Schemas", items: { type: "string" }, ui: { group: "advanced" } },
  },
};
const secretSchema: JsonSchema = {
  required: ["password"],
  properties: { password: { type: "string", title: "Password", format: "password", writeOnly: true } },
};

// Trimmed copy of the custom-rest preset's config_schema from the live catalog.
const restSchema: JsonSchema = {
  $defs: {
    Endpoint: {
      type: "object",
      required: ["name", "path"],
      properties: {
        name: { type: "string", title: "Tool name", description: "Lowercase, e.g. list_orders.", ui: { placeholder: "list_orders" } },
        method: { type: "string", title: "Method", enum: ["GET", "POST"], default: "GET", ui: { widget: "select" } },
        path: { type: "string", title: "Path", maxLength: 500, ui: { placeholder: "/v1/orders/{order_id}" } },
        description: { type: "string", title: "What it returns", default: "" },
        params: { type: "array", title: "Parameters", items: { $ref: "#/$defs/EndpointParam" } },
        items_path: { anyOf: [{ type: "string" }, { type: "null" }], default: null, title: "Result list path" },
      },
    },
    EndpointParam: {
      type: "object",
      required: ["name"],
      properties: {
        name: { type: "string", title: "Name" },
        location: { type: "string", enum: ["path", "query"], default: "query", title: "In" },
        type: { type: "string", enum: ["string", "integer", "number", "boolean"], default: "string", title: "Type" },
        required: { type: "boolean", default: false, title: "Required" },
        description: { anyOf: [{ type: "string" }, { type: "null" }], default: null, title: "Description" },
        enum: { anyOf: [{ type: "array", items: { type: "string" } }, { type: "null" }], default: null, title: "Allowed values" },
      },
    },
  },
  required: ["base_url"],
  properties: {
    base_url: { type: "string", title: "Base URL", ui: { group: "connection", placeholder: "https://api.example.com" } },
    auth_type: { type: "string", title: "Authentication", enum: ["none", "bearer", "basic"], default: "bearer", ui: { group: "credentials", widget: "select" } },
    headers: { type: "object", title: "Extra headers", additionalProperties: { type: "string" }, ui: { group: "advanced", widget: "keyvalue" } },
    openapi_spec: { anyOf: [{ type: "string" }, { type: "null" }], default: null, title: "OpenAPI spec (paste)", ui: { group: "operations", widget: "code" } },
    endpoints: { type: "array", title: "Endpoints", items: { $ref: "#/$defs/Endpoint" }, ui: { group: "operations", widget: "endpoints" } },
  },
};

function RestHarness({ onValues }: { onValues: (v: Record<string, unknown>) => void }) {
  const [values, setValues] = useState(() => initialValues(restSchema));
  return (
    <SchemaForm
      schema={restSchema}
      values={values}
      onChange={(v) => {
        setValues(v);
        onValues(v);
      }}
      errorPrefix="config"
      idPrefix="r"
    />
  );
}

function Harness({ onValues }: { onValues: (v: Record<string, unknown>) => void }) {
  const [values, setValues] = useState(() => initialValues(schema));
  return (
    <SchemaForm
      schema={schema}
      values={values}
      onChange={(v) => {
        setValues(v);
        onValues(v);
      }}
      errorPrefix="config"
      idPrefix="t"
    />
  );
}

describe("<SchemaForm>", () => {
  it("renders fields from the schema with defaults and an advanced section", async () => {
    let latest: Record<string, unknown> = {};
    render(<Harness onValues={(v) => (latest = v)} />);
    expect(screen.getByLabelText(/Host/)).toHaveAttribute("placeholder", "db.example.com");
    expect(screen.getByLabelText(/Port/)).toHaveValue(5432);
    expect(screen.queryByLabelText(/SSL mode/)).toBeNull(); // collapsed
    await userEvent.click(screen.getByRole("button", { name: /advanced/i }));
    expect(screen.getByLabelText(/SSL mode/)).toHaveValue("require");

    await userEvent.type(screen.getByLabelText(/Host/), "db.acme.com");
    await userEvent.type(screen.getByLabelText(/Schemas/), "public, sales");
    expect(latest.host).toBe("db.acme.com");
    expect(latest.schemas).toEqual(["public", "sales"]);
  });

  it("renders secrets as password inputs, blank meaning unchanged when editing", () => {
    render(<SchemaForm schema={secretSchema} values={{}} onChange={() => undefined} errorPrefix="secret" idPrefix="s" keepSecrets />);
    const input = screen.getByLabelText(/Password/);
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("placeholder", "•••••••• (unchanged)");
  });

  it("renders code, key/value and endpoint widgets from ui.widget and $defs", async () => {
    let latest: Record<string, unknown> = {};
    render(<RestHarness onValues={(v) => (latest = v)} />);

    // Required marker, anyOf [string, null] collapsed into a plain text input with the outer title.
    expect(screen.getByText("Base URL").textContent).toContain("*");
    expect(screen.getByText("Operations")).toBeInTheDocument();

    // code: multi-line monospace textarea
    const spec = screen.getByLabelText(/OpenAPI spec \(paste\)/);
    expect(spec.tagName).toBe("TEXTAREA");
    expect(spec).toHaveClass("mono");

    // endpoints builder
    await userEvent.click(screen.getByRole("button", { name: "+ Add endpoint" }));
    await userEvent.type(screen.getByLabelText(/Tool name/), "list_orders");
    await userEvent.type(screen.getByLabelText(/^Path/), "/v1/orders");
    await userEvent.selectOptions(screen.getByLabelText(/^Method/), "POST");
    await userEvent.click(screen.getByRole("button", { name: "+ Add parameter" }));
    await userEvent.type(screen.getByLabelText(/^Name/), "status");
    await userEvent.type(screen.getByLabelText(/Allowed values/), "open, closed");

    // keyvalue lives in the advanced group
    await userEvent.click(screen.getByRole("button", { name: /advanced/i }));
    await userEvent.click(screen.getByRole("button", { name: "+ Add" }));
    await userEvent.type(screen.getByLabelText("Header 1"), "X-Team");
    await userEvent.type(screen.getByLabelText("Value 1"), "data");

    await userEvent.type(screen.getByLabelText(/Base URL/), "https://api.acme.com");
    const out = coerceValues(restSchema, latest);
    expect(out).toEqual({
      base_url: "https://api.acme.com",
      auth_type: "bearer",
      headers: { "X-Team": "data" },
      endpoints: [
        {
          name: "list_orders",
          method: "POST",
          path: "/v1/orders",
          params: [{ name: "status", location: "query", type: "string", required: false, enum: ["open", "closed"] }],
        },
      ],
    });
  });

  it("hides fields that don't apply and supports a boolean checkbox", async () => {
    const onChange = vi.fn();
    const s: JsonSchema = {
      properties: {
        verbose: { type: "boolean", title: "Verbose", default: false },
        api_key_name: { anyOf: [{ type: "string" }, { type: "null" }], default: null, title: "API key name" },
      },
    };
    render(<SchemaForm schema={s} values={initialValues(s)} onChange={onChange} errorPrefix="config" idPrefix="b" hidden={new Set(["api_key_name"])} />);
    expect(screen.queryByLabelText(/API key name/)).toBeNull();
    await userEvent.click(screen.getByText("Verbose"));
    expect(onChange).toHaveBeenLastCalledWith({ verbose: true, api_key_name: "" });
  });

  it("only masks fields that are passwords, not every write-only secret", () => {
    const s: JsonSchema = {
      required: ["username", "password"],
      properties: {
        username: { anyOf: [{ type: "string", format: "password", writeOnly: true }, { type: "null" }], title: "Account email", ui: { group: "credentials" } },
        password: { anyOf: [{ type: "string", format: "password", writeOnly: true }, { type: "null" }], title: "API token", ui: { group: "credentials", widget: "password" } },
      },
    };
    render(<SchemaForm schema={s} values={initialValues(s)} onChange={() => undefined} errorPrefix="secret" idPrefix="j" />);
    expect(screen.getByLabelText(/Account email/)).toHaveAttribute("type", "text");
    expect(screen.getByLabelText(/API token/)).toHaveAttribute("type", "password");
    expect(screen.getByText("API token").textContent).toContain("*");
  });

  it("shows server field errors on nested endpoint fields", () => {
    const error = new ApiError(422, "validation_error", "Invalid", [{ loc: ["body", "config", "endpoints", "0", "path"], message: "Path must start with /" }]);
    render(
      <SchemaForm
        schema={restSchema}
        values={{ ...initialValues(restSchema), endpoints: [{ name: "x", path: "v1" }] }}
        onChange={() => undefined}
        error={error}
        errorPrefix="config"
        idPrefix="e"
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Path must start with /");
  });

  it("coerces types and drops empty optional values", () => {
    expect(coerceValues(schema, { host: "h", port: "6543", database: "d", sslmode: "require", schemas: [] })).toEqual({
      host: "h",
      port: 6543,
      database: "d",
      sslmode: "require",
      schemas: [],
    });
    expect(coerceValues(schema, { host: "h", port: "", database: "", schemas: [] })).toEqual({ host: "h", database: "", schemas: [] });
  });
});
