# Persyst frontend

Vite + React 19 + TypeScript (strict), plain CSS with design tokens. The design is specified in [`../FRONTEND_LOOK.md`](../FRONTEND_LOOK.md).

## Run (with the backend)

```powershell
# terminal 1: API (from backend/). "demo" gives canned answers without an OpenAI key.
$env:PERSYST_LLM_PROVIDER = "demo"; uv run uvicorn app.main:create_app --factory --port 8000

# terminal 2: UI (from frontend/)
npm install
npm run dev            # http://localhost:5173 (proxies /api -> 127.0.0.1:8000)
```

- Demo login: Tenant ID `8NWJ-DHM5`, username `admin`, password `demo-passphrase-2026`.
- The platform console is at `/platform`. Create a staff login with `backend/scripts/create_platform_admin.py`.

## Checks

```powershell
npm run typecheck
npm test               # Vitest + Testing Library
npm run build
```

## API types
These are generated from the backend, never hand-written:

```powershell
cd ../backend; uv run python scripts/export_openapi.py; cd ../frontend; npm run gen:api
```

## Map
- `src/styles/`: tokens (exactly as specified), global, app shell.
- `src/components/`:
  - shell: TopBar, RolePill, StatusOrb
  - chat: AnswerCard, Disclosure, `details/` panels, Composer, Conversation, EmptyState
  - `orbs/`: three.js metaballs plus the SVG fallback
  - connectors: SchemaForm, DataTree, TestChecklist, AccessEditor
  - `ui/`: shared primitives
- `src/routes/`:
  - `auth/`: login, register (with the Tenant ID reveal), recovery, invite, password
  - `chat/`: the page, the `useChat` stream hook, and the event reducer in `state.ts`
  - `connect/`: catalog, wizard, source detail, requests, people, usage, audit
  - `platform/`: the staff console
- `src/lib/`:
  - `api/`: the client, endpoints, SSE parser and generated schema
  - `markdown.tsx`, auth context, theme, Lenis
