import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AgentOrb } from "./AgentOrb";

describe("AgentOrb", () => {
  it("renders an svg orb and the caption for every mood without throwing", () => {
    const moods = ["idle", "calm", "read", "check", "query", "retry", "verify", "write", "flow"] as const;
    for (const mood of moods) {
      const { unmount, container } = render(<AgentOrb mood={mood} caption={`Phase ${mood}`} />);
      expect(container.querySelector("svg")).toBeInTheDocument();
      expect(screen.getByText(`Phase ${mood}`)).toBeInTheDocument();
      unmount();
    }
  });

  it("renders with no caption element when caption is omitted", () => {
    render(<AgentOrb mood="calm" />);
    expect(screen.queryByRole("status")).toBeNull();
  });
});
