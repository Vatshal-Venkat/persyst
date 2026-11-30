import { describe, expect, it } from "vitest";

import { SseParser } from "./sse";

describe("SseParser", () => {
  it("parses events split across arbitrary chunk boundaries", () => {
    const parser = new SseParser();
    const stream = 'event: step\ndata: {"phase":"thinking"}\n\nevent: delta\ndata: {"text":"Hel';
    expect(parser.push(stream)).toEqual([{ event: "step", data: { phase: "thinking" } }]);
    expect(parser.push('lo"}\n\n')).toEqual([{ event: "delta", data: { text: "Hello" } }]);
  });

  it("handles CRLF and skips malformed events", () => {
    const parser = new SseParser();
    const out = parser.push('event: done\r\ndata: {"status":"complete"}\r\n\r\nevent: x\r\ndata: {broken\r\n\r\n');
    expect(out).toEqual([{ event: "done", data: { status: "complete" } }]);
  });
});
