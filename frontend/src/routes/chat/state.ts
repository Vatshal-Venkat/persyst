import type { Mood } from "../../components/orbs/moods";
import { moodForPhase } from "../../components/orbs/moods";
import type { ChatMessageOut } from "../../lib/api/types";

export interface ExecutionView {
  id: string;
  sourceId: string | null;
  sourceName: string;
  status: "running" | "ok" | "rejected" | "error";
  query: string;
  columns: { name: string; type?: string | null }[];
  rows: unknown[][];
  rowCount: number;
  truncated: boolean;
  durationMs?: number;
  errorCode?: string | null;
  errorMessage?: string | null;
}

export interface AnswerView {
  id?: string;
  status: "streaming" | "complete" | "clarify" | "refused" | "error" | "cancelled";
  text: string;
  understoodAs?: string | null;
  notices: string[];
  clarify?: { question: string; options: string[] } | null;
  executions: ExecutionView[];
  timeline: { label: string; ms: number }[];
  durationMs?: number;
  mood: Mood;
  caption: string;
  error?: string;
  /** Loaded from history: render statically (no word reveal). */
  fromHistory: boolean;
}

export interface Exchange {
  key: string;
  question: string;
  answer: AnswerView;
}

export function newAnswer(): AnswerView {
  return {
    status: "streaming",
    text: "",
    notices: [],
    executions: [],
    timeline: [],
    mood: "calm",
    caption: "Thinking",
    fromHistory: false,
  };
}

function upsert(list: ExecutionView[], id: string, patch: Partial<ExecutionView>): ExecutionView[] {
  const index = list.findIndex((e) => e.id === id);
  if (index === -1) {
    return [
      ...list,
      {
        id,
        sourceId: null,
        sourceName: "",
        status: "running",
        query: "",
        columns: [],
        rows: [],
        rowCount: 0,
        truncated: false,
        ...patch,
      },
    ];
  }
  const copy = list.slice();
  copy[index] = { ...copy[index]!, ...patch };
  return copy;
}

const str = (v: unknown): string => (typeof v === "string" ? v : "");

/** Apply one SSE event to an answer (pure). */
export function applyEvent(answer: AnswerView, event: string, data: Record<string, unknown>): AnswerView {
  switch (event) {
    case "message":
      return { ...answer, id: str(data.assistant_message_id) };
    case "notice":
      return { ...answer, notices: [...answer.notices, str(data.text)] };
    case "step": {
      const { mood, caption } = moodForPhase(str(data.phase), str(data.source) || undefined);
      return { ...answer, mood, caption };
    }
    case "understood_as":
      return { ...answer, understoodAs: str(data.text) };
    case "delta":
      return { ...answer, text: answer.text + str(data.text) };
    case "tool_started":
      return {
        ...answer,
        executions: upsert(answer.executions, str(data.execution_id), {
          sourceId: str(data.source_id) || null,
          sourceName: str(data.source_name),
          query: str(data.query),
          status: "running",
        }),
      };
    case "tool_result":
      return {
        ...answer,
        executions: upsert(answer.executions, str(data.execution_id), {
          sourceId: str(data.source_id) || null,
          sourceName: str(data.source_name),
          query: str(data.query),
          status: "ok",
          columns: (data.columns as ExecutionView["columns"]) ?? [],
          rows: (data.rows as unknown[][]) ?? [],
          rowCount: Number(data.row_count ?? 0),
          truncated: Boolean(data.truncated),
          durationMs: Number(data.duration_ms ?? 0),
        }),
      };
    case "tool_error":
      return {
        ...answer,
        executions: upsert(answer.executions, str(data.execution_id), {
          sourceId: str(data.source_id) || null,
          sourceName: str(data.source_name),
          query: str(data.query),
          status: str(data.code) === "query_failed" ? "error" : "rejected",
          errorCode: str(data.code),
          errorMessage: str(data.message),
        }),
      };
    case "clarify":
      return {
        ...answer,
        clarify: { question: str(data.question), options: (data.options as string[]) ?? [] },
      };
    case "done":
      return {
        ...answer,
        status: (str(data.status) as AnswerView["status"]) || "complete",
        timeline: (data.timeline as AnswerView["timeline"]) ?? answer.timeline,
        durationMs: Number(data.duration_ms ?? 0) || answer.durationMs,
        mood: "idle",
      };
    case "error":
      return { ...answer, status: "error", error: str(data.message) || "Something went wrong.", mood: "idle" };
    default:
      return answer;
  }
}

/** Rebuild exchanges from stored messages. */
export function exchangesFromHistory(messages: ChatMessageOut[]): Exchange[] {
  const out: Exchange[] = [];
  for (const m of messages) {
    if (m.role === "user") {
      out.push({ key: m.id, question: m.content, answer: { ...newAnswer(), status: "cancelled", fromHistory: true } });
      continue;
    }
    const last = out[out.length - 1];
    if (!last) continue;
    const meta = m.meta as Record<string, unknown>;
    const error = meta.error as { message?: string } | undefined;
    last.answer = {
      id: m.id,
      status: (m.status === "streaming" ? "cancelled" : m.status) as AnswerView["status"],
      text: m.content,
      understoodAs: (meta.interpreted_question as string | null) ?? null,
      notices: (meta.notices as string[]) ?? [],
      clarify: (meta.clarify as AnswerView["clarify"]) ?? null,
      timeline: (meta.timeline as AnswerView["timeline"]) ?? [],
      durationMs: (meta.duration_ms as number | undefined) ?? undefined,
      executions: m.executions.map((e) => ({
        id: e.id,
        sourceId: e.source_id ?? null,
        sourceName: e.source_name ?? "",
        status: e.status as ExecutionView["status"],
        query: e.query ?? "",
        columns: e.columns as ExecutionView["columns"],
        rows: e.preview_rows,
        rowCount: e.row_count,
        truncated: e.truncated,
        durationMs: e.duration_ms,
        errorCode: e.error_code,
        errorMessage: e.error_message,
      })),
      mood: "idle",
      caption: "",
      error: error?.message,
      fromHistory: true,
    };
  }
  return out;
}
