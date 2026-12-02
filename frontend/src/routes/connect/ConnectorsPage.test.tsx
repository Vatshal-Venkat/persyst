import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { CatalogEntry, SourceSummary } from "../../lib/api/types";
import { ConnectorsPage } from "./ConnectorsPage";

const listSources = vi.fn();
const getCatalog = vi.fn();
vi.mock("../../lib/api/endpoints", () => ({
  sources: { list: () => listSources() },
  catalog: { get: () => getCatalog() },
  requests: { list: vi.fn() },
}));

function entry(id: string, name: string): CatalogEntry {
  return {
    id,
    name,
    category: "databases",
    engine: "sql",
    status: "available",
    description: "",
    docs_url: null,
    keywords: [],
    help: null,
    profile_choices: [],
    config_schema: null,
    secret_schema: null,
  } as unknown as CatalogEntry;
}

function source(patch: Partial<SourceSummary>): SourceSummary {
  return {
    id: "s1",
    name: "Sales DB",
    description: null,
    preset_id: "postgres",
    engine: "sql",
    status: "connected",
    ...patch,
  } as SourceSummary;
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/connect"]}>
      <Routes>
        <Route path="/connect" element={<ConnectorsPage />} />
        <Route path="/connect/new" element={<div>Catalog page</div>} />
        <Route path="/connect/new/:id" element={<div>Wizard page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("ConnectorsPage", () => {
  it("shows a status strip summarising connected/needs-attention sources", async () => {
    listSources.mockResolvedValue([
      source({ id: "a", status: "connected" }),
      source({ id: "b", status: "connected" }),
      source({ id: "c", status: "error" }),
    ]);
    getCatalog.mockResolvedValue({ egress_ips: [], entries: [entry("postgres", "PostgreSQL")] });
    renderPage();

    const stats = await screen.findByLabelText("Connector status");
    expect(stats).toHaveTextContent("2 connected");
    expect(stats).toHaveTextContent("1 needs attention");
    expect(stats).toHaveTextContent("3 total");
  });

  it("offers one-click quick-start shortcuts when nothing is connected yet", async () => {
    listSources.mockResolvedValue([]);
    getCatalog.mockResolvedValue({
      egress_ips: [],
      entries: [entry("postgres", "PostgreSQL"), entry("github", "GitHub")],
    });
    renderPage();

    expect(await screen.findByText("No connectors yet")).toBeInTheDocument();
    const shortcut = await screen.findByRole("button", { name: "PostgreSQL" });
    await userEvent.click(shortcut);
    expect(await screen.findByText("Wizard page")).toBeInTheDocument();
  });
});
