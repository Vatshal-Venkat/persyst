/**
 * A tiny Markdown subset rendered as React elements — never raw HTML.
 * Supports: headings, paragraphs, bullet lists, numbered lists, pipe tables, **bold**, `code`,
 * [links](https://...) and bare https URLs (http/https only; anything else stays plain text).
 * Optionally wraps every word in a span (with a --i index) for the word-by-word reveal,
 * and turns the first mention of known items into small pill links.
 */
import type { CSSProperties, ReactNode } from "react";

export type Block =
  | { type: "p"; text: string }
  | { type: "h"; text: string }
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
    const heading = /^#{1,6}\s+(.*)$/.exec(line);
    if (heading) {
      flush();
      blocks.push({ type: "h", text: (heading[1] ?? "").replace(/^\*\*(.*)\*\*$/, "$1") });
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

const LINK = /^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/;
const URL_RE = /^https?:\/\/[^\s<>()]+$/;
const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\)|https?:\/\/[^\s<>()]+)/g;

/** Only http(s) links ever become anchors; the URL is re-checked by the browser parser. */
function safeHref(raw: string): string | null {
  try {
    const u = new URL(raw);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

function shortUrl(href: string): string {
  const u = new URL(href);
  const path = u.pathname.replace(/\/$/, "");
  const shown = u.host.replace(/^www\./, "") + (path.length > 32 ? path.slice(0, 30) + "…" : path);
  return shown;
}

function renderLink(label: ReactNode[], href: string, key: string): ReactNode {
  return (
    <a key={key} className="md-link" href={href} target="_blank" rel="noreferrer noopener">
      {label}
      <span className="md-link-arrow" aria-hidden="true">↗</span>
    </a>
  );
}

function renderInline(text: string, state: RenderState, keyBase: string): ReactNode[] {
  return text.split(INLINE).flatMap((part, i): ReactNode[] => {
    if (!part) return [];
    const key = `${keyBase}-${i}`;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return [<strong key={key}>{renderInline(part.slice(2, -2), state, key)}</strong>];
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return [<code key={key}>{renderWords(part.slice(1, -1), state, key)}</code>];
    }
    const link = LINK.exec(part);
    if (link) {
      const href = safeHref(link[2] ?? "");
      const label = link[1] ?? "";
      if (href) return [renderLink(renderWords(label, state, key), href, key)];
      return renderWords(link[1] ?? "", state, key);
    }
    if (URL_RE.test(part)) {
      // Keep trailing sentence punctuation outside the link.
      const m = /^(.*?)([.,;:!?'"”]*)$/.exec(part);
      const href = safeHref(m?.[1] ?? part);
      if (href) {
        return [renderLink(renderWords(shortUrl(href), state, key), href, key), ...(m?.[2] ? [m[2]] : [])];
      }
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
          case "h":
            return (
              <h4 key={k} className="md-h">
                {renderInline(block.text, state, k)}
              </h4>
            );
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
