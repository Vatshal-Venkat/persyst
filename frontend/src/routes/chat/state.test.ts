import { describe, expect, it } from "vitest";

import { applyEvent, exchangesFromHistory, newAnswer } from "./state";

describe("applyEvent", () => {
  it("builds an answer from a realistic event sequence", () => {
    const events: [string, Record<string, unknown>][] = [
      ["message", { assistant_message_id: "a1" }],
      ["step", { phase: "thinking" }],
      ["understood_as", { text: "Orders last month" }],
      ["step", { phase: "querying", source: "Sales DB" }],
      ["tool_started", { execution_id: "e1", source_id: "s1", source_name: "Sales DB", query: "SELECT 1" }],
      ["tool_result", { execution_id: "e1", source_id: "s1", source_name: "Sales DB", query: "SELECT 1", columns: [{ name: "n" }], rows: [[42]], row_count: 1, truncated: false, duration_ms: 9 }],
      ["step", { phase: "writing" }],
      ["delta", { text: "42 " }],
      ["delta", { text: "orders." }],
      ["done", { status: "complete", duration_ms: 1200, timeline: [{ label: "Model", ms: 800 }] }],
    ];
    let a = newAnswer();
    const moods: string[] = [];
    for (const [event, data] of events) {
      a = applyEvent(a, event, data);
      moods.push(a.mood);
    }
    expect(a.id).toBe("a1");
    expect(a.understoodAs).toBe("Orders last month");
    expect(a.text).toBe("42 orders.");
    expect(a.executions).toHaveLength(1);
    expect(a.executions[0]).toMatchObject({ status: "ok", rows: [[42]], rowCount: 1, sourceName: "Sales DB" });
    expect(a.status).toBe("complete");
    expect(a.durationMs).toBe(1200);
    expect(moods).toContain("query");
    expect(moods).toContain("write");
    expect(a.mood).toBe("idle");
  });

  it("records rejected and failed queries", () => {
    let a = newAnswer();
    a = applyEvent(a, "tool_error", { execution_id: "e1", source_name: "DB", query: "DELETE", code: "not_select", message: "Only SELECT" });
    a = applyEvent(a, "tool_error", { execution_id: "e2", source_name: "DB", query: "SELECT 1/0", code: "query_failed", message: "division by zero" });
    expect(a.executions.map((e) => e.status)).toEqual(["rejected", "error"]);
  });

  it("maps step phases to moods and captions", () => {
    const a = applyEvent(newAnswer(), "step", { phase: "retrying" });
    expect(a.mood).toBe("retry");
    expect(a.caption).toBe("Fixing query");
  });
});

describe("exchangesFromHistory", () => {
  it("pairs user and assistant messages", () => {
    const ex = exchangesFromHistory([
      { id: "u1", role: "user", content: "How many?", status: "complete", meta: {}, created_at: "", executions: [] },
      {
        id: "a1",
        role: "assistant",
        content: "2.",
        status: "complete",
        meta: { interpreted_question: "Count orders", timeline: [], notices: [], duration_ms: 500 },
        created_at: "",
        executions: [
          { id: "e1", source_id: "s1", source_name: "DB", tool_name: "run_sql", status: "ok", query: "SELECT", columns: [{ name: "n" }], row_count: 1, truncated: false, preview_rows: [[2]], error_code: null, error_message: null, duration_ms: 3 },
        ],
      },
    ]);
    expect(ex).toHaveLength(1);
    expect(ex[0]!.question).toBe("How many?");
    expect(ex[0]!.answer).toMatchObject({ text: "2.", understoodAs: "Count orders", fromHistory: true, durationMs: 500 });
    expect(ex[0]!.answer.executions[0]!.rows).toEqual([[2]]);
  });
});
