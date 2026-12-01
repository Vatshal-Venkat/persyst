import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api/client";
import type { Schema, SchemaObject } from "../lib/api/types";
import { DataTree } from "./DataTree";

function obj(patch: Partial<SchemaObject> & Pick<SchemaObject, "path" | "kind">): SchemaObject {
  return {
    name: patch.path,
    namespace: null,
    row_estimate: null,
    exposed: false,
    description: null,
    synonyms: [],
    columns: [],
    source_description: null,
    details: {},
    requires_confirmation: false,
    confirmed: false,
    needs_review: false,
    fingerprint: `fp-${patch.path}`,
    ...patch,
  };
}

function schemaOf(objects: SchemaObject[]): Schema {
  return { synced_at: null, version: 1, truncated: false, diff: {}, stale_exposures: [], objects };
}

const mcpSchema = schemaOf([
  obj({
    path: "search_issues",
    kind: "tool",
    name: "Search issues",
    source_description: "Searches issues. <b>not html</b>",
    details: { tool_name: "search_issues", input_schema: { type: "object", properties: { q: { type: "string" } } }, annotations: { readOnlyHint: true } },
  }),
  obj({
    path: "create_issue",
    kind: "tool",
    requires_confirmation: true,
    details: { tool_name: "create_issue", input_schema: { type: "object", properties: { title: { type: "string" } } }, annotations: { destructiveHint: false } },
  }),
]);

describe("<DataTree>", () => {
  it("requires the 'does not modify data' confirmation before saving an unannotated tool", async () => {
    const onSave = vi.fn();
    render(<DataTree schema={mcpSchema} onSave={onSave} saving={false} />);

    expect(screen.getByText("Tools")).toBeInTheDocument();
    expect(screen.getByText("Read-only")).toBeInTheDocument();
    // Tools are enabled one by one: no select-all checkbox for the group.
    expect(screen.getAllByRole("checkbox")).toHaveLength(2);

    await userEvent.click(screen.getByText("create_issue"));
    const confirm = screen.getByRole("group", { name: /confirm create_issue/i });
    expect(confirm).toHaveTextContent(/doesn't mark the tool as read-only/);
    // The parameters and annotations are shown verbatim so the admin can judge.
    expect(screen.getByText("Input schema")).toBeInTheDocument();
    expect(screen.getByText(/"destructiveHint": false/)).toBeInTheDocument();

    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.click(within(confirm).getByText("This tool does not modify data"));
    expect(save).toBeEnabled();
    await userEvent.click(save);
    expect(onSave).toHaveBeenCalledWith({
      objects: [{ path: "create_issue", description: null, synonyms: [], columns: [], confirm: true, fingerprint: "fp-create_issue" }],
    });
  });

  it("renders untrusted tool descriptions as plain text", async () => {
    const { container } = render(<DataTree schema={mcpSchema} onSave={() => undefined} saving={false} />);
    await userEvent.click(screen.getByRole("button", { name: "Details for search_issues" }));
    expect(screen.getByText("Searches issues. <b>not html</b>")).toBeInTheDocument();
    expect(container.querySelector(".tree-detail b")).toBeNull();
  });

  it("flags tools that changed since they were enabled and badges confirmed ones", () => {
    render(
      <DataTree
        schema={schemaOf([
          obj({ path: "a", kind: "tool", exposed: true, requires_confirmation: true, needs_review: true }),
          obj({ path: "b", kind: "tool", exposed: true, requires_confirmation: true, confirmed: true }),
        ])}
        onSave={() => undefined}
        saving={false}
      />,
    );
    expect(screen.getAllByText("Needs review").length).toBeGreaterThan(0);
    expect(screen.getByText(/1 item has changed/)).toBeInTheDocument();
    expect(screen.getByText("Confirmed read-only")).toBeInTheDocument();
    // The changed one must be confirmed again; the confirmed one doesn't need it.
    expect(screen.getByRole("group", { name: /confirm a/i })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: /confirm b/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("groups REST projects and operations and shows the HTTP method", () => {
    render(
      <DataTree
        schema={schemaOf([
          obj({ path: "acme/api", kind: "project", details: { scope: "repository" } }),
          obj({ path: "list_pulls", kind: "operation", details: { request: { method: "GET", path: "/repos/{repo}/pulls" } } }),
          obj({ path: "search_code", kind: "operation", requires_confirmation: true, details: { request: { method: "POST", path: "/search" } } }),
        ])}
        onSave={() => undefined}
        saving={false}
      />,
    );
    expect(screen.getByText("Repositories")).toBeInTheDocument();
    expect(screen.getByText(/can only search the repositories you select/)).toBeInTheDocument();
    expect(screen.getByText("Operations")).toBeInTheDocument();
    expect(screen.getByText("GET")).toBeInTheDocument();
    expect(screen.getByText("POST")).toBeInTheDocument();
    expect(screen.getByText("/repos/{repo}/pulls")).toBeInTheDocument();
  });

  it("maps server objects.<i>.confirm errors back to the row", async () => {
    const schema = schemaOf([obj({ path: "orders", kind: "operation", requires_confirmation: true, confirmed: true, exposed: true })]);
    const onSave = vi.fn();
    const { rerender } = render(<DataTree schema={schema} onSave={onSave} saving={false} />);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    const error = new ApiError(422, "confirmation_required", "Confirm", [{ loc: ["body", "objects", "0", "confirm"], message: "Confirm this operation doesn't modify data." }]);
    rerender(<DataTree schema={schema} onSave={onSave} saving={false} error={error} />);
    expect(screen.getByText("Confirm this operation doesn't modify data.")).toBeInTheDocument();
  });

  it("keeps the column editor for Mongo collections", async () => {
    render(
      <DataTree
        schema={schemaOf([
          obj({
            path: "orders",
            kind: "collection",
            namespace: "shop",
            columns: [{ name: "email", type: "string", nullable: true, hidden: false, description: null, pii_suspect: true }],
          }),
        ])}
        onSave={() => undefined}
        saving={false}
      />,
    );
    expect(screen.getByText(/1 fields/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Details for orders" }));
    expect(screen.getByText("email")).toBeInTheDocument();
    expect(screen.getByText("PII")).toBeInTheDocument();
  });
});
