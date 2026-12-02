import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { newAnswer, type AnswerView } from "../routes/chat/state";
import { AnswerCard } from "./AnswerCard";

function answer(patch: Partial<AnswerView>): AnswerView {
  return { ...newAnswer(), status: "complete", fromHistory: true, ...patch };
}

const okExecution = {
  id: "ex1",
  sourceId: "s1",
  sourceName: "Sales DB",
  status: "ok" as const,
  query: 'SELECT COUNT(*) AS "orders" FROM "orders" LIMIT 1001',
  columns: [{ name: "orders" }, { name: "revenue" }],
  rows: [[2, "200.50"]],
  rowCount: 1,
  truncated: false,
  durationMs: 12,
};

describe("<AnswerCard>", () => {
  it("shows understood-as, text, meta line and disclosures", async () => {
    const { container } = render(
      <AnswerCard
        answer={answer({
          text: "There are **2** orders.",
          understoodAs: "Total orders, all time",
          executions: [okExecution],
          timeline: [
            { label: "Model", ms: 900 },
            { label: "Query Sales DB", ms: 40 },
          ],
          durationMs: 1500,
        })}
      />,
    );
    expect(screen.getByText("Understood as")).toBeInTheDocument();
    expect(screen.getByText("Total orders, all time")).toBeInTheDocument();
    expect(container.querySelector(".answer-text strong")?.textContent).toBe("2");
    expect(container.querySelector(".answer-orb-filled")).not.toBeNull();
    expect(container.querySelector(".answer-meta")?.textContent).toBe("Sales DB · 1 row · 1.5 s");

    const table = screen.getByRole("button", { name: /table/i });
    expect(table).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(table);
    expect(table).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByRole("cell", { name: "200.50" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "revenue" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /csv/i })).toHaveAttribute("href", "/api/v1/tool-executions/ex1/export.csv");

    await userEvent.click(screen.getByRole("button", { name: /^sql/i }));
    expect(await screen.findByText(/SELECT COUNT/)).toBeInTheDocument();
  });

  it("uses a hollow orb for refusals and a dashed orb for errors", () => {
    const { container, rerender } = render(<AnswerCard answer={answer({ status: "refused", text: "No sources." })} />);
    expect(container.querySelector(".answer-orb-hollow")).not.toBeNull();
    rerender(<AnswerCard answer={answer({ status: "error", error: "The AI provider is busy." })} />);
    expect(container.querySelector(".answer-orb-error")).not.toBeNull();
    expect(screen.getByText("The AI provider is busy.")).toBeInTheDocument();
  });

  it("flags numbers that no query backs up", () => {
    render(<AnswerCard answer={answer({ text: "Revenue was 1200." })} />);
    expect(screen.getByText(/isn't backed by a query result/)).toBeInTheDocument();
  });

  it("shows blocked queries in the query panel", async () => {
    render(
      <AnswerCard
        answer={answer({
          text: "I can only read data.",
          executions: [{ ...okExecution, id: "ex2", status: "rejected", rows: [], rowCount: 0, query: "DELETE FROM orders", errorMessage: "Only read-only SELECT queries are allowed." }],
        })}
      />,
    );
    expect(screen.queryByRole("button", { name: /table/i })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^sql/i }));
    expect(await screen.findByText("Blocked")).toBeInTheDocument();
    expect(screen.getByText("Only read-only SELECT queries are allowed.")).toBeInTheDocument();
  });

  it("renders clarifying options as chips that send the choice", async () => {
    const onOption = vi.fn();
    render(<AnswerCard answer={answer({ status: "clarify", text: "Which revenue?", clarify: { question: "Which revenue?", options: ["Gross", "Net"] } })} onOption={onOption} />);
    await userEvent.click(screen.getByRole("button", { name: "Net" }));
    expect(onOption).toHaveBeenCalledWith("Net");
  });

  it("disables every clarify option once one is picked, keeping the picked one visibly chosen", async () => {
    const onOption = vi.fn();
    render(
      <AnswerCard
        answer={answer({ status: "clarify", text: "Which revenue?", clarify: { question: "Which revenue?", options: ["Gross", "Net", "Both"] } })}
        onOption={onOption}
      />,
    );
    const net = screen.getByRole("button", { name: "Net" });
    await userEvent.click(net);

    expect(onOption).toHaveBeenCalledTimes(1);
    expect(net).toBeDisabled();
    expect(net).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Gross" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Both" })).toBeDisabled();

    // A second click on the already-picked option (or any other) doesn't resend it.
    await userEvent.click(net);
    await userEvent.click(screen.getByRole("button", { name: "Gross" }));
    expect(onOption).toHaveBeenCalledTimes(1);
  });

  it("shows the thinking orbs with a caption while waiting", () => {
    render(<AnswerCard answer={{ ...newAnswer(), caption: "Querying Sales DB", mood: "query" }} />);
    expect(screen.getByRole("status")).toHaveTextContent("Querying Sales DB");
  });
});
