# Persyst — Frontend Look & Feel

| | |
|---|---|
| **Status** | Owner's spec (authoritative for all UI). Part B is the spec as provided, verbatim. Part A maps it onto Persyst. |
| **Date** | 2026-11-30 |
| **Related** | [PRD.md](PRD.md) (screens & flows, Connector UI §9) · [TECHSTACK.md](TECHSTACK.md) · [ARCHITECTURE.md](ARCHITECTURE.md) |

If Part A and Part B ever disagree on **visual** rules, Part B wins. Part A only fills in placeholders and extends the same language to screens Part B doesn't cover.

---

# Part A — Applying the spec to Persyst

## A1. Placeholders
| Placeholder | Persyst value |
|---|---|
| `[APP NAME]` | **PERSYST** (wordmark, caps) |
| `[DATA SOURCE]` | The tenant's connected sources (databases, Jira, GitHub, custom APIs, MCP servers, files) |
| `[MODE A / MODE B]` | **`Ask` / `Connect`** (decided). `Connect` is visible to tenant admins only; members see no toggle, just the source picker. |
| Optional dropdown pill picker | **Source picker**: `Auto` (default) or pin one or more sources (PRD Q-11). Searchable list of the user's accessible sources, each with a small StatusOrb for source health. |
| Right-side icon buttons | History · Usage/limits · Theme toggle · **Account** (shows company name + **Tenant ID** in mono with copy, role, sign out). Admins also get a **Connectors** shortcut if the mode toggle is not adopted. |
| Status orb | Polls `GET /api/v1/healthz`. Also reused for **source health** across the app: up = connected, degraded = schema drift or intermittent failures, down = error/disabled. |

## A2. Backend → UI mapping (chat)

**SSE events → thinking-orb moods + caption** (ARCHITECTURE §6.1):

| SSE event / phase | Mood | Caption |
|---|---|---|
| request sent, waiting for first token | `calm` | THINKING |
| planning / reading schema (`describe_table`, `list_tables`, `tools/list`) | `read` | READING SCHEMA |
| `tool_started` (run_sql / run_mongo) | `query` | QUERYING SALES DB |
| `tool_started` (REST/MCP tool) | `query` | ASKING JIRA / GITHUB / <SOURCE> |
| validator running before execution | `check` | CHECKING QUERY |
| `tool_error`, then retry | `retry` | FIXING QUERY |
| `tool_result` received | `verify` | VERIFYING RESULTS |
| `delta` streaming the answer | `write` | WRITING ANSWER |
| idle / empty screen | `idle` | (none) |
| multi-source turn moving between tools | `flow` | COMBINING SOURCES |

**Answer card parts → data:**

| Spec element | Persyst data |
|---|---|
| Answer orb: filled / hollow / dashed | answered / refusal or out of exposed scope (PRD Q-8) / error |
| Notice line ("backup model used") | Fallback LLM model used, quota warning (≥80%), "results truncated at 1,000 rows" |
| "UNDERSTOOD AS …" | `interpreted_question` from the agent (PRD Q-15, P0) |
| Meta line | sources used · row/item counts · total time · (optional) tokens |
| Warning note (dashed) | Anything unverified: answer text not backed by a tool result, MCP tool not annotated read-only, stale schema |
| Disclosure **SQL n** / **Query n** | `rendered_query` per tool execution (SQL, Mongo pipeline, JQL, HTTP `GET /path?…`, MCP tool + args) in the Code panel |
| Disclosure **Table n rows** | Result table from `tool_executions` (authoritative numbers; Load more; CSV download via `/tool-executions/{id}/export.csv`) |
| Disclosure **Documents** / **Issues** / **Items** | Jira issues, GitHub issues/PRs, API items: bold title + "Open ↗" to the real URL + excerpt; inline "KEY-123 ↗" pills on first mention in the answer |
| Disclosure **Timeline** | One row per step (LLM plan, validate, each tool call, summarize) with ink bars proportional to time |
| Clarifying-question chips | When the agent asks "Which project did you mean?", the options are shown as chips |

## A3. Extending the language to the other screens

The same rules apply everywhere: monochrome tokens only, 1px hairlines, 2px corners, no fills or shadows, uppercase micro-labels, lots of air, `--column` 760px for reading screens. Management screens may widen to **1040px**.

**Layout system (owner request, 2026-12-02):** layout tokens in `tokens.css` (`--wide` 1180px workspace, fluid `--gutter`, 8px spacing scale `--s1…--s9`, `--fs-display`/`--fs-title`). Connect screens use a sticky left sidebar (hairline rail, ink tick on the active section) beside the page, collapsing to a tab row under 960px. Page heads: micro eyebrow ("Workspace · Sources") above a large light title. Stats are a three-cell hairline grid with 40px light numbers. Lists get a column-label row. Sign-in/registration are split-screen on wide screens (brand panel with the idle orb, numbered value points | form). The orbs themselves are unchanged.

| Screen | Treatment |
|---|---|
| **Login** | Centred column (max 380px). Wordmark on top. Uppercase micro-labels `TENANT ID` / `USERNAME` / `PASSWORD`. Inputs are hairline-strong boxes, 2px radius, ink border on focus; the Tenant ID input is set in **mono**, auto-formats `XXXX-XXXX`. Primary button = ink fill, paper text, square. "Remember Tenant ID" checkbox (hairline square, ink when checked). Links "Forgot password" · "Forgot Tenant ID" · "Register your company". Small idle orb cluster above the form (medium size). Error = role="status" line in the dashed warning box, generic copy. |
| **Register** | Same form style. On success, a full-screen reveal: orbs in `check` mood pull into one still drop, then the **Tenant ID** appears in large mono (~40px, letter-spacing 0.12em) with a copy pill and the line "You'll need this to sign in. Share it with your team." Continue → onboarding. |
| **Onboarding checklist** | Numbered hairline rows `01 CONNECT A SOURCE`, `02 CHOOSE WHAT THE AI CAN SEE`, … Done rows get a filled orb; pending rows a hollow orb. |
| **Connectors list** | Hairline-separated rows (no cards): StatusOrb · name · type (muted) · counts (tabular) · last sync (muted). Row hover gray-1. Header actions as pill chips: `REQUESTS 2`, `+ ADD`. |
| **Catalog** | Search input (composer style). Category filter as a segmented pill (same sliding `layoutId`). Tiles in a grid divided by hairlines (a border grid, not filled cards); vendor logos rendered **monochrome** (`currentColor` SVG); name 13px; "SOON" micro-label for coming-soon. "BUILD YOUR OWN" and "CAN'T FIND YOUR TOOL?" sections set off by uppercase section titles. |
| **Connection wizard** | Stepper as uppercase micro-labels `01 CONNECT — 02 TEST — 03 CHOOSE — 04 ACCESS — 05 REVIEW`; active step in ink, done steps ink with a small filled orb, upcoming muted. Forms rendered by `SchemaForm` from JSON Schema with the login input style. Secret fields show `••••••` + "Replace" text button. Egress-IP box = hairline box with mono IPs and copy pills. |
| **Test connection** | Vertical checklist: per-stage orb (pulsing while running → filled = pass, hollow = skipped, dashed = fail) + label + muted detail. Overall progress uses the composer's scanning-streak effect along the box top. |
| **Choose data** | Tree with hairline indents; checkboxes are hairline squares; hidden columns struck through in muted; PII flag as a tiny hairline pill `PII`. Descriptions edit inline (click → hairline input). MCP / API operations listed with mono names; non-read-only items carry the dashed warning box with the confirmation checkbox. |
| **Source detail** | Tabs as text buttons with an ink underline that slides (`layoutId`). Health history = row of tiny orbs (one per check). Activity = hairline table. |
| **Requests** | Hairline table; status as a pill micro-label (`REQUESTED`, `PLANNED`, `AVAILABLE`); a timeline like the answer Timeline panel. |
| **Usage** | Large tabular numbers (34px, weight 300) for tokens/cost this month vs quota; quota as a 1px ink bar on a gray-2 track; per-user/source breakdown as hairline tables with proportional 1px ink bars (same as the Timeline panel). |
| **Users** | Hairline table; role as a pill toggle (`ADMIN`/`MEMBER`, sliding pill); invite form in composer style. |
| **Platform console** | Same language; a small `PLATFORM` micro-label next to the wordmark distinguishes it from the tenant app. |
| **Destructive confirmations** | Modal = paper panel, hairline-strong border, no backdrop blur (backdrop = paper at 80% opacity). Type-to-confirm input. Destructive button = ink outline (still monochrome; danger is conveyed by copy, not colour). |
| **Toasts / notices** | Top-centre hairline-strong box, role="status", fade + blur-in like the orb caption. |

> **Colour rule consequence:** there is no red, green or amber anywhere, except one owner-approved exception (2026-12-01): **connection status** uses `--ok` (green) for connected / check passed and `--err` (red) for error / check failed, on the status orb and its status word only. Everything else stays monochrome (warnings, drafts and disabled sources keep the orb fill states). Status is still always shown with **orb fill + word** (CONNECTED / DEGRADED / ERROR), so it never relies on colour alone.

## A3b. Owner addition (2026-11-30): three.js, GSAP, Lenis

| Library | Where | Notes |
|---|---|---|
| **three.js** | Thinking orbs | Metaball fragment shader: a core plus 6 droplets with a steep `(r/d)^4` falloff, so they stay separate and bridge only when touching (real mercury melt). Fill = `--orb`, re-read on theme change. Loaded lazily (own chunk). The Part B SVG goo-filter version is the fallback when WebGL is missing (and in tests). The physics (`orbs/moods.ts`) is shared by both renderers. |
| **GSAP** | Choreography | Mood parameters glide between moods; hairlines draw themselves across on first view (`<Hairline>`); timeline bars grow; usage numbers count up. |
| **Lenis** | Smooth scrolling | Main scroll areas (chat, Connect, platform). Chat glides to the newest answer. Disabled for reduced motion. |

All three respect `prefers-reduced-motion` (static orbs, no tweens, native scroll).

## A4. Component inventory (beyond Part B's deliverables)
`SchemaForm` (JSON Schema → fields), `Field` / `TextInput` / `SecretInput` / `TenantIdInput` / `Select` / `Checkbox`, `Stepper`, `Tabs`, `HairlineTable`, `SchemaTree`, `TestChecklist`, `CatalogGrid`, `Modal`, `Toast`, `Pill`, `IconButton`, `CopyPill`, `UsageBar`, `AccountMenu`, `SourcePicker`.

---

# Part B — Spec as provided (verbatim)

Build the frontend for [APP NAME], a chat app where users ask questions in plain English and get
answers from [DATA SOURCE]. Frontend only: assume a backend API exists (I'll give endpoints separately);
use a small typed API client and mock data until it's wired up.

## Stack
- Vite + React 19 + TypeScript (strict). No UI library, no Tailwind: plain CSS files with CSS variables.
- `motion` (motion/react) for animation. Fonts: `@fontsource-variable/inter`, `@fontsource-variable/jetbrains-mono`.
- Vitest + Testing Library for tests.
- All styling via design tokens below. No other colours, no shadows, no gradients except where stated.

## Design language: strict monochrome, editorial, quiet
Black, white and five grays only. Every border is a 1px "hairline". Square corners (2px) except pills and
circles. No shadows, no cards with fills. Lots of air. Uppercase micro-labels with wide letter-spacing.
Dark is the default theme; light is the same scale flipped.

### tokens.css (use exactly)
```css
@import "@fontsource-variable/inter";
@import "@fontsource-variable/jetbrains-mono";
:root, :root[data-theme="dark"] {
  --paper:#000; --ink:#fff; --gray-1:#0d0d0d; --gray-2:#1f1f1f; --gray-3:#3a3a3a; --gray-4:#8a8a8a; --gray-5:#c4c4c4;
  --line:var(--gray-2); --line-strong:var(--gray-3); --muted:var(--gray-4); --orb:#fff; color-scheme:dark;
}
:root[data-theme="light"] {
  --paper:#fff; --ink:#000; --gray-1:#f6f6f6; --gray-2:#e6e6e6; --gray-3:#c9c9c9; --gray-4:#6b6b6b; --gray-5:#3b3b3b;
  --orb:#000; color-scheme:light;
}
:root {
  --hairline:1px solid var(--line); --hairline-strong:1px solid var(--line-strong);
  --font:"Inter Variable",system-ui,-apple-system,"Segoe UI",sans-serif;
  --mono:"JetBrains Mono Variable",ui-monospace,"Cascadia Code",monospace;
  --radius-pill:999px; --radius:2px;
  --ease:cubic-bezier(0.22,1,0.36,1); --ease-in-out:cubic-bezier(0.65,0,0.35,1);
  --t-fast:160ms; --t:320ms; --t-slow:700ms; --column:760px;
}
```

### Global
body: 15px, line-height 1.6, letter-spacing -0.005em, antialiased, background/color transition var(--t).
::selection inverts (ink bg, paper text). :focus-visible = 1px ink outline, 3px offset.
Links: no underline, a hairline-strong bottom border that turns ink on hover.
Thin scrollbars in gray-3. Honour prefers-reduced-motion (kill animations/transitions).

## Layout
Full-height CSS grid: top bar / scrolling conversation / composer pinned at bottom.
Content column: max-width 760px, centred, 24px side padding (16px under 640px).

### Top bar
3-column grid (1fr auto 1fr), 14px 24px padding, hairline bottom border.
- Left: wordmark, the app name in caps, 12px, weight 500, letter-spacing 0.42em (0.24em on mobile).
- Centre: a segmented pill toggle for [MODE A / MODE B] (2px padding, hairline-strong, pill radius;
  options 12.5px muted; the active option has an ink pill behind it that SLIDES between options using
  motion `layoutId` with a spring (stiffness 420, damping 36), text turns paper colour). Optional
  dropdown pill picker next to it (searchable list panel, hairline, items highlight gray-1).
- Right: a status orb + 30px circular hairline icon buttons (history, usage/limits, theme toggle).
  Icon buttons' border turns ink on hover. Dropdown panels: absolute, 8px below, hairline-strong
  border, paper background, 280–320px wide, uppercase 10px section titles (letter-spacing 0.12em).

### Status orb (backend health)
9px circle, 1px ink border. up = filled ink, "breathing" (scale 0.82→1, 3.2s) plus a ripple ring
expanding to 3.2x and fading. degraded = half-filled (linear-gradient 50/50). down = hollow, muted border.

### Empty state
Centred: the large thinking-orb cluster (idle mood), title 34px weight 300 letter-spacing -0.03em,
muted 14px subtitle (max 460px), then wrapping example-question chips.
Chip: 8px 16px, hairline-strong pill, 13px gray-5; hover = ink border + ink text; active = inverted.

### Conversation
- User question: right-aligned; a tiny "YOU" label (10.5px, uppercase, letter-spacing 0.18em, muted)
  above 17px text (max 85% width). Each exchange separated by a hairline top border.
- Answer: 2-column grid (11px orb column | text), 18px gap, 26px vertical padding.
  - Answer orb: 11px filled ink circle. Hollow for refusal/out-of-scope, dashed muted for error.
  - Optional notice line (e.g. "backup model used"): small muted text in a hairline box.
  - Optional "UNDERSTOOD AS <rewritten question>" line (uppercase micro-label + text).
  - Text: 15.5px, line-height 1.7, rendered from a tiny Markdown subset (paragraphs, bullets, numbered
    lists, pipe tables, **bold**, `code`) built as React elements, never raw HTML.
  - Word-by-word reveal: every word is a span with `--i` index; CSS animation fades each in
    (opacity 0→1, translateY 3px→0, blur 3px→0, 0.42s var(--ease)), delay min(var(--i) * 22ms, 2.4s).
    Blocks also rise in with motion (y 8, blur 6px, staggered 0.07s). Full text is in the DOM from the
    start (screen readers, copy). Reduced motion = no word spans.
  - Meta line under the answer: 12px muted, tabular numbers, items separated by " · " in gray-3
    (sources, "3 documents", "2.5 s").
  - Warning note for anything unverified: dashed hairline box, 13px gray-5.
  - Disclosure bar: hairline top+bottom, row of text buttons (12.5px muted → ink when open/hover)
    with a chevron and a count ("SQL 1", "Table 701 rows", "Labels 9", "Timeline"). Each opens a panel
    below with a height/opacity animation:
    - Code panel: mono, hairline box.
    - Table panel: hairline-bordered scroll area, sticky header (11px uppercase muted, letter-spacing
      0.1em), 13.5px cells, row hover gray-1, "Load more" chip, CSV download.
    - Documents panel: list of sources, each with a bold title + "Open ↗" link and a 13px gray-5 excerpt.
      Items the answer mentions are listed first, and the first mention of each item in the answer
      text gets a tiny inline pill link "label ↗" (11px, hairline-strong pill, muted → gray-5 on hover).
    - Timeline panel: one row per step with a 1px ink bar proportional to its time.
  - Clarifying questions show option chips under the answer.

### Thinking state: liquid orbs (the signature element)
While waiting, show an SVG cluster of a core circle + ~6 droplets that drift, touch and MELT into each
other like mercury, via an SVG goo filter:
```html
<filter id="goo" x="-30%" y="-30%" width="160%" height="160%">
  <feGaussianBlur in="SourceGraphic" stdDeviation="9" result="blur"/>
  <feColorMatrix in="blur" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 21 -9"/>
</filter>
```
Fill = currentColor (var(--orb)); behind it a faint halo circle (opacity 0.14, blur 22px) that glows
0.1↔0.22 when active. Animate with a requestAnimationFrame physics loop (not CSS): each droplet moves on
two out-of-sync sine rhythms so the path never repeats, swells with the core's pulse, and the whole
cluster rotates slowly. Support "moods" with parameters {speed, spread, pulse, spin, core size}; the
current parameters GLIDE toward the target so mood changes never jump. Moods: idle (laziest), calm,
write (fast tight swirl), retry (jittery), check (pull into one still drop), query (heartbeat),
read (wide slow drift), flow (smooth), verify (quick ticks). Map backend progress steps to moods.
Below the orbs: a caption in 12px uppercase, letter-spacing 0.14em, muted, with pulsing dots; it fades
in (blur 4px→0) each time the step changes. Large size (250x225) on the empty screen, medium inline in
the conversation aligned with the answer-orb column. Reduced motion = static droplets.

### Composer (bottom)
Footer with a paper→transparent gradient upwards (the only gradient). Composer: hairline-strong box
(square), 8px 8px 8px 18px padding, border turns ink on focus. Auto-growing textarea, muted placeholder.
Send button: 34px ink circle with a paper arrow; nudges 2px right on hover; disabled = hollow muted.
While waiting, a thin 1px light streak scans along the composer's top edge
(30% wide, linear-gradient transparent→ink→transparent, 1.6s infinite). Enter sends, Shift+Enter
newline. Small muted hint line below (11.5px).

### Theme toggle
Toggles data-theme on <html> between dark/light, remembered in localStorage (wrapped in try/catch).
Colours transition with var(--t).

## Behaviour
- Stream answers from a streaming endpoint (fetch + ReadableStream / SSE); show progress steps → orb moods.
- Poll a /health endpoint for the status orb.
- History panel: past conversations (truncated question, relative time), "New" button.
- Accessible: real buttons, aria-pressed on the toggle, aria-expanded on disclosures, role="status"
  for notices, visible focus, everything keyboard-usable.
- Responsive down to 360px: top bar centre wraps, title shrinks, no horizontal scroll.

## Deliverables
tokens.css, global.css, app.css, component CSS beside components; components: TopBar, RolePill (mode
toggle), StatusOrb, ThinkingOrbs (+ moods.ts), EmptyState, Conversation, AnswerCard, Disclosure,
details (table/code/documents/timeline), Composer, ThemeToggle, HistoryMenu; lib/markdown.tsx;
tests for markdown, answer card and the toggle.
