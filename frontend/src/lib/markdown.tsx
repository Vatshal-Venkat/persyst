/**
 * A tiny Markdown subset rendered as React elements — never raw HTML.
 * Supports: paragraphs, bullet lists, numbered lists, pipe tables, **bold**, `code`.
 * Optionally wraps every word in a span (with a --i index) for the word-by-word reveal,
 * and turns the first mention of known items into small pill links.
 */
import type { CSSProperties, ReactNode } from "react";

export type Block =
  | { type: "p"; text: string }
  | { type: "ul"; items: string[] }
  | { type: "ol"; items: string[] }
  | { type: "table"; head: string[]; rows: string[][] };

const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;
const TABLE_ROW = /^\s*\|.*\|\s*$/;
const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n/g, "\n").split("\n");
  const blocks: Block[] = [];
  let para: string[] = [];
  const flush = () => {
    if (para.length) blocks.push({ type: "p", text: para.join(" ").trim() });
    para = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i] ?? "";
    if (!line.trim()) {
      flush();
      continue;
    }
    const next = lines[i + 1] ?? "";
    if (TABLE_ROW.test(line) && TABLE_SEP.test(next)) {
      flush();
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && TABLE_ROW.test(lines[i] ?? "")) {
        rows.push(cells(lines[i] ?? ""));
        i++;
      }
      i--;
      blocks.push({ type: "table", head, rows });
      continue;
    }
    const bullet = BULLET.exec(line);
    const numbered = NUMBERED.exec(line);
    if (bullet || numbered) {
      flush();
      const type = bullet ? "ul" : "ol";
      const re = bullet ? BULLET : NUMBERED;
      const items: string[] = [];
      while (i < lines.length) {
        const m = re.exec(lines[i] ?? "");
        if (!m) break;
        items.push((m[1] ?? "").trim());
        i++;
      }
      i--;
      blocks.push({ type, items });
      continue;
    }
    // Headings aren't in the subset: render their text as a bold paragraph.
    const heading = /^#{1,6}\s+(.*)$/.exec(line);
    if (heading) {
      flush();
      blocks.push({ type: "p", text: `**${heading[1]}**` });
      continue;
    }
    para.push(line.trim());
  }
  flush();
  return blocks;
}

export interface Mention {
  label: string;
  href: string;
}

interface RenderState {
  words: boolean;
  index: number;
  mentioned: Set<string>;
  mentions: Mention[];
}

function renderWords(text: string, state: RenderState, keyBase: string): ReactNode[] {
  if (!state.words) return [text];
  const out: ReactNode[] = [];
  text.split(/(\s+)/).forEach((part, i) => {
    if (!part) return;
    if (/^\s+$/.test(part)) {
      out.push(part);
      return;
    }
    out.push(
      <span key={`${keyBase}w${i}`} className="w" style={{ "--i": state.index++ } as CSSProperties}>
        {part}
      </span>,
    );
  });
  return out;
}

function renderMentions(text: string, state: RenderState, keyBase: string): ReactNode[] {
  for (const m of state.mentions) {
    if (state.mentioned.has(m.label)) continue;
    const at = text.indexOf(m.label);
    if (at === -1) continue;
    state.mentioned.add(m.label);
    return [
      ...renderMentions(text.slice(0, at), state, `${keyBase}a`),
      <a key={`${keyBase}m`} className="mention-pill" href={m.href} target="_blank" rel="noreferrer noopener">
        {m.label} ↗
      </a>,
      ...renderMentions(text.slice(at + m.label.length), state, `${keyBase}b`),
    ];
  }
  return renderWords(text, state, keyBase);
}

const INLINE = /(\*\*[^*]+\*\*|`[^`]+`)/g;

function renderInline(text: string, state: RenderState, keyBase: string): ReactNode[] {
  return text.split(INLINE).flatMap((part, i): ReactNode[] => {
    if (!part) return [];
    const key = `${keyBase}-${i}`;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return [<strong key={key}>{renderMentions(part.slice(2, -2), state, key)}</strong>];
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return [<code key={key}>{renderWords(part.slice(1, -1), state, key)}</code>];
    }
    return renderMentions(part, state, key);
  });
}

export function Markdown({
  text,
  words = false,
  mentions = [],
  className,
}: {
  text: string;
  /** Wrap words in spans for the reveal animation. */
  words?: boolean;
  mentions?: Mention[];
  className?: string;
}) {
  const state: RenderState = { words, index: 0, mentioned: new Set(), mentions };
  const blocks = parseMarkdown(text);
  return (
    <div className={className}>
      {blocks.map((block, b) => {
        const k = `b${b}`;
        switch (block.type) {
          case "p":
            return <p key={k}>{renderInline(block.text, state, k)}</p>;
          case "ul":
            return (
              <ul key={k}>
                {block.items.map((item, i) => (
                  <li key={i}>{renderInline(item, state, `${k}-${i}`)}</li>
                ))}
              </ul>
            );
          case "ol":
            return (
              <ol key={k}>
                {block.items.map((item, i) => (
                  <li key={i}>{renderInline(item, state, `${k}-${i}`)}</li>
                ))}
              </ol>
            );
          case "table":
            return (
              <div key={k} className="md-table">
                <table>
                  <thead>
                    <tr>
                      {block.head.map((h, i) => (
                        <th key={i}>{renderInline(h, state, `${k}-h${i}`)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, r) => (
                      <tr key={r}>
                        {row.map((cell, c) => (
                          <td key={c}>{renderInline(cell, state, `${k}-${r}-${c}`)}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
        }
      })}
    </div>
  );
}
