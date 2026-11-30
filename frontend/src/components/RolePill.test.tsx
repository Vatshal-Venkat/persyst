import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { RolePill } from "./RolePill";

describe("<RolePill>", () => {
  it("marks the active mode with aria-pressed", () => {
    render(<RolePill mode="ask" onChange={() => undefined} />);
    expect(screen.getByRole("button", { name: "Ask" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Connect" })).toHaveAttribute("aria-pressed", "false");
  });

  it("reports the chosen mode", async () => {
    const onChange = vi.fn();
    render(<RolePill mode="ask" onChange={onChange} />);
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(onChange).toHaveBeenCalledWith("connect");
  });

  it("renders the sliding ink pill only behind the active option", () => {
    const { container, rerender } = render(<RolePill mode="ask" onChange={() => undefined} />);
    expect(container.querySelectorAll(".segmented-ink")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Ask" }).querySelector(".segmented-ink")).not.toBeNull();
    rerender(<RolePill mode="connect" onChange={() => undefined} />);
    expect(screen.getByRole("button", { name: "Connect" }).querySelector(".segmented-ink")).not.toBeNull();
  });
});
