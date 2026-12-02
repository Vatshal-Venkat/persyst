import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { EmptyState } from "./EmptyState";

const navigate = vi.fn();
vi.mock("react-router", () => ({ useNavigate: () => navigate }));

let isAdmin = false;
vi.mock("../lib/auth", () => ({ useIsAdmin: () => isAdmin }));

describe("EmptyState", () => {
  it("greets the user and lists examples as clickable cards", async () => {
    const onExample = vi.fn();
    render(
      <EmptyState name="Venkat" examples={["How many orders?", "Top customers?"]} hasSources onExample={onExample} />,
    );
    expect(screen.getByText("Ask anything, Venkat.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /How many orders\?/ }));
    expect(onExample).toHaveBeenCalledWith("How many orders?");
  });

  it("shows which sources it can answer from", () => {
    render(
      <EmptyState
        examples={[]}
        hasSources
        sources={[{ id: "s1", name: "Sales DB" }, { id: "s2", name: "GitHub" }]}
        onExample={vi.fn()}
      />,
    );
    expect(screen.getByText("Sales DB")).toBeInTheDocument();
    expect(screen.getByText("GitHub")).toBeInTheDocument();
  });

  it("offers an admin a way to connect a source when there are none", async () => {
    isAdmin = true;
    render(<EmptyState examples={[]} hasSources={false} onExample={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "Connect a source" }));
    expect(navigate).toHaveBeenCalledWith("/connect/new");
    isAdmin = false;
  });

  it("doesn't offer the CTA to a non-admin with no sources", () => {
    render(<EmptyState examples={[]} hasSources={false} onExample={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Connect a source" })).toBeNull();
  });
});
