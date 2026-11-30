import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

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
