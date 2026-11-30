# Persyst — Product Requirements Document (MVP)

| | |
|---|---|
| **Status** | Draft v0.2 — pre-build |
| **Date** | 2026-11-30 |
| **Source** | `Multi-Tenant AI-Driven Data Access Platform.pdf` (design brief), refined here |
| **Related** | [ARCHITECTURE.md](ARCHITECTURE.md) · [TECHSTACK.md](TECHSTACK.md) · [CLAUDE.md](CLAUDE.md) |

### Changelog
- **v0.2:**
  - Connector scope widened to "connect anything": databases, SaaS tools (Jira, etc.), custom APIs and MCP servers. Universal custom connectors let tenants add tools we don't support yet, and a "Request a connector" flow notifies our team.
  - Self-registration with a system-generated **Tenant ID**; login is Tenant ID + username + password.
  - MVP pilots are run by us, so no data-sharing or compliance restrictions apply.
  - The on-prem agent moves out of the MVP; we assume customers allowlist our egress IPs.
  - Region decided (us-east-1).
- **v0.1:** Initial draft.

---

## 1. Summary

Persyst is a multi-tenant SaaS that lets a company **connect any of its tools and data sources** (databases, warehouses, SaaS apps like Jira, custom/internal APIs, MCP servers, spreadsheets) and lets its employees **ask questions in plain English** through a chat interface. Persyst turns each question into validated, read-only calls against that company's own connections and returns the answer **with the query/call and the result shown**, so users can check it.

The MVP supports **4–5 tenants** on one deployment. For the MVP, **we are the pilot users**: our team registers the tenants, connects the sources and uses the chat. Each tenant's data, credentials, chat history and usage are fully isolated.

## 2. Problem

- Company data is spread across databases, warehouses, SaaS tools (Jira, Slack, Salesforce…), spreadsheets and internal APIs.
- Business users can't query most of these directly, so they wait on engineers or analysts.
- Generic AI chatbots can't see private data, and each integration is custom work.
- Companies won't adopt a tool that might leak data between customers, write to their systems, or run up unbounded LLM costs.

## 3. Goals and non-goals

### Goals (MVP)
1. **Connect anything.** A tenant admin can connect any database, SaaS tool, custom API or MCP server from one connector UI. If no ready-made connector exists, they can add it themselves through a **universal connector** (custom SQL, custom REST/OpenAPI, custom MCP) **and** request it, which notifies our team.
2. **Self-serve onboarding:** a company registers, gets a unique **Tenant ID**, and its admin connects a first source in under 15 minutes.
3. A user asks a question and gets a correct answer from that tenant's connections, with the executed query/call shown.
4. **Zero cross-tenant data exposure**, enforced and tested at every layer.
5. **Read-only by construction**: no write, DDL or side-effecting call reaches a customer system.
6. Per-tenant usage tracking and quotas.

### Non-goals (MVP)
- Write actions (INSERT/UPDATE, creating Jira tickets, posting to Slack).
- Cross-source joins in one query (the agent *may* call two sources in one turn and combine the answers in text).
- On-prem / customer-hosted connector agent. This comes after the MVP; for now we assume customers allowlist our egress IPs.
- RAG over unstructured documents (Phase 2).
- Billing/payments, SSO/SAML, mobile apps, fine-tuning.

## 4. Users and personas

| Persona | Who | Needs |
|---|---|---|
| **Platform Admin** (Persyst team) | Us | See all tenants (metadata only), suspend tenants, **receive and triage connector requests**, publish new connectors to the catalog, watch health and usage. Cannot read tenant data or chats. |
| **Tenant Admin** | The person who registered the company, plus anyone they promote | Connect and configure sources, choose what the AI can see, create/invite users, assign source access, view usage and audit logs. |
| **Tenant Member** | Employees | Ask questions, see answers with queries, revisit conversations, export results. |

## 5. Identity, registration & login

### 5.1 Identifiers
| Identifier | Who sets it | Uniqueness | Notes |
|---|---|---|---|
| **Tenant ID** | **System-generated** at registration, immutable | Globally unique | Format `XXXX-XXXX` from an unambiguous alphabet (Crockford base32, no I/L/O/U). Example: `7K3M-9QXD`. Case-insensitive on input. Acts as the company's login identifier. |
| Company name | Registrant | **Not unique.** Two companies can both be "Acme" | Display only |
| **Username** | User | **Unique within the tenant** | 3–32 chars, `a-z 0-9 . _ -`, case-insensitive. `john` can exist in Acme (`7K3M-9QXD`) and in another Acme (`R2TB-6WHF`). |
| Email | User | Unique within the tenant | Used for password reset and "forgot Tenant ID"; not used to log in |
| Internal IDs | System | UUIDs | Never shown to users; used as DB keys |

> **Interpretation to confirm:** a username only needs to be unique inside its company, so login takes **Tenant ID + username + password**, like an AWS account ID + IAM user. If you'd rather have usernames unique across the whole platform, login could drop the Tenant ID. That's a small change at this stage.

The Tenant ID identifies the company; it is **not a secret or a security boundary**. The password is. Login errors are always the generic "Invalid Tenant ID, username or password", so they never reveal whether a tenant or username exists.

### 5.2 Registration (new company)
1. **Sign up** page: company name, your full name, email, username, password (+ confirm).
2. The system creates the tenant, **generates the Tenant ID**, and creates this user as the **Tenant Admin**.
3. A confirmation screen shows the Tenant ID in large type, with a copy button and the note "You'll need this to sign in. Share it with your teammates." The same details are emailed.
4. The admin lands in the app with an onboarding checklist: ① Connect a source ② Choose what the AI can see ③ Add your team ④ Ask your first question.

Abuse guard: `SIGNUP_MODE` config = `open` (default for MVP) or `invite_code` (requires a code issued by the platform team). Signup is rate-limited per IP.

### 5.3 Adding users to a tenant
- **Invite (P0):** the admin enters an email and role. The invitee gets a link, chooses their **own username and password**, and joins the tenant. The Tenant ID is shown on the accept page.
- **Create directly (P0):** the admin creates a username and a temporary password, and the user must change the password at first login. Useful when email isn't set up yet.
- **Join request (P1):** a person enters a Tenant ID on "Join a company", fills in username/password/email, and the request waits for admin approval.

### 5.4 Login & recovery
- Login form: **Tenant ID · Username · Password**, with a "Remember Tenant ID on this device" checkbox.
- **Forgot password:** Tenant ID + username (or email) → reset link to the email on file.
- **Forgot Tenant ID:** enter email → we email every Tenant ID associated with that email. The response is the same whether or not the email exists.
- Lockout: after 5 failed attempts per (tenant, username), exponential backoff. Separate per-IP rate limit.
- Passwords: minimum 12 characters, checked against a breached-password list, hashed with Argon2id.

## 6. Connectors — "connect anything"

### 6.1 Strategy
We can't hand-build every tool before the MVP. Instead, coverage comes from **a small set of connector engines** plus **catalog presets** on top of them:

| Engine (code) | Covers | Escape hatch for tenants |
|---|---|---|
| **SQL engine** | Any SQL database/warehouse with a supported dialect | **"Other SQL database"**: pick a supported dialect and enter host, port and credentials |
| **Document engine** | MongoDB (later Elasticsearch/OpenSearch, DynamoDB) | — |
| **REST engine** | Any HTTP/JSON API: Jira, GitHub, HubSpot, internal APIs… | **"Custom API"**: base URL + auth + import OpenAPI spec or define endpoints manually |
| **GraphQL engine** (P1) | GraphQL APIs (GitHub v4, Shopify, Linear…) | **"Custom GraphQL"**: endpoint + auth + schema introspection |
| **MCP engine** | Any remote MCP server (vendor-hosted or the customer's own) | **"Custom MCP server"**: URL + auth, discover tools |
| **Files engine** | CSV/Excel uploads (later Google Sheets/Drive, S3) | — |

A **preset** is a declarative catalog entry (YAML) on top of an engine: logo, auth fields, base URL, ready-made tools such as "Search Jira issues with JQL", and setup help text. **Adding a new tool to the catalog usually means writing a preset, not code.** That keeps "let our team know so we can add it" fast.

### 6.2 Connector catalog — MVP coverage

| Category | Connector | Engine | Priority |
|---|---|---|---|
| **Databases** | PostgreSQL (+ Aurora, Supabase, Neon, Timescale, CockroachDB presets) | SQL | P0 |
| | MySQL / MariaDB (+ Aurora MySQL, PlanetScale presets) | SQL | P0 |
| | Microsoft SQL Server / Azure SQL | SQL | P0 |
| | Oracle | SQL | P1 |
| | MongoDB / Atlas | Document | P0 |
| | Elasticsearch / OpenSearch, DynamoDB | Document | P2 |
| **Warehouses** | Snowflake | SQL | P0 |
| | Google BigQuery | SQL | P0 |
| | Amazon Redshift, ClickHouse, Databricks SQL | SQL | P1 |
| **SaaS tools** | **Jira** (Cloud, API token) | REST preset | P0 |
| | **GitHub** (fine-grained read-only PAT; repos as exposure; tools: search issues/PRs, get issue/PR, list PRs, list commits, list workflow runs; engine injects `repo:` qualifiers so search stays within exposed repos) | REST preset | P0 |
| | **Confluence** (API token), **Slack** (bot token; only channels the bot is invited to, and the admin picks channels), **HubSpot** (private app token), **Notion** (integration token; only pages shared with the integration) | REST presets, "beta" label | P0 (M4) |
| | Salesforce (SOQL validator + connected app), Google Sheets | REST presets | P1 |
| | Zendesk, ServiceNow, Linear, Asana, Freshdesk… | REST/MCP presets | P2 (on request) |
| **Custom** | **Custom REST API** (OpenAPI import or manual endpoints) | REST | P0 |
| | **Custom MCP server** (remote, Streamable HTTP) | MCP | P0 |
| | Custom GraphQL API | GraphQL | P1 |
| | Other SQL database (any supported dialect) | SQL | P0 |
| **Files** | CSV / Excel upload | Files | P0 |
| **Private networks** | SSH tunnel (bastion) option on any DB connector | Transport | P1 |
| | On-prem connector agent | Transport | Post-MVP |
| **Missing?** | **Request a connector** | — | P0 |

**Authentication types supported by engines:** username/password, connection string parts, API key (header or query), bearer token, basic auth (e.g. Jira email + API token), service-account JSON (BigQuery, Google), key-pair (Snowflake) — **P0**. OAuth 2.0 authorization-code flow ("Sign in with Atlassian/Google/Slack" buttons) and OAuth for MCP servers — **P1**, because each vendor needs a registered OAuth app. Token-based auth covers all P0 connectors.

### 6.3 "Request a connector" flow (P0)
1. Requests can come from: a "Can't find your tool?" card at the end of every catalog search, a **Request** button on "Coming soon" cards, and a link in the custom connector wizards.
2. Form: tool name (with autocomplete over known tools), website/docs URL, what they want to ask about it (free text), urgency, and "I set it up as a custom connector in the meantime" (checkbox).
3. On submit:
   - The request is saved and shows in the tenant's **Requests** list as `Requested`.
   - **Our team is notified immediately**: an email to the team inbox, a Slack message via webhook, and an entry in the Platform Admin **Connector Requests** queue. Duplicate requests for the same tool are grouped with a counter.
4. The platform team moves a request through `Requested → Planned → In progress → Available` (or `Declined` with a reason). The requesting tenant admin gets an in-app and email notification on each change, and when it ships: "Jira is now available, connect it."

### 6.4 Read-only policy per engine
| Engine | Rule |
|---|---|
| SQL | Single SELECT only, validated; read-only transaction; timeout; row cap; read-only DB user recommended (checked) |
| Document | Find/aggregate only; write stages denied |
| REST/GraphQL | GET endpoints and GraphQL **queries** allowed. A POST endpoint (e.g. a search API) is allowed only when the admin explicitly marks it "read-only operation". Mutations are never allowed. |
| MCP | All tools off by default. Admin enables tools individually. Tools not annotated `readOnlyHint` need an explicit admin confirmation ("This tool does not modify data") and are labelled in the UI. |

## 7. Core user journeys

### J1 — Register a company (Tenant Admin)
Sign up → Tenant ID generated and shown → onboarding checklist (§5.2).

### J2 — Connect a database (Tenant Admin)
Connectors → Add → PostgreSQL → form → Test (staged checks incl. read-only privilege check) → choose tables/columns → set access → Save. Status `Connected`.

### J3 — Connect Jira (Tenant Admin)
Add → Jira → site URL (`acme.atlassian.net`), account email, API token (with "how to create a token" help) → Test (calls the "myself" endpoint) → choose which **projects** are visible → choose which **tools** are enabled (Search issues by JQL, Get issue, List projects, List sprints) → access → Save.

### J4 — Connect a tool we don't have (Tenant Admin)
Search "Acme Internal ERP" → no result → "Can't find it?" card with two actions: **Add as custom API / custom MCP** and **Request it from Persyst**. The admin does both: imports the ERP's OpenAPI spec, enables 3 GET endpoints, and submits a request. Our team gets a Slack ping.

### J5 — Ask a question (Tenant Member)
"How many P1 bugs are open in project APP, and which customers in our DB reported them?" The agent calls Jira (JQL search), then Postgres (SELECT customers by ids), and answers. Both calls show as expandable steps with their query and result table.

### J6 — Govern (Tenant Admin)
Usage (tokens, cost, queries per user/source), audit log, disable a source instantly, manage users and roles.

### J7 — Triage requests (Platform Admin)
Connector Requests queue sorted by request count → set status → write the preset → publish → requesters are notified.

## 8. Functional requirements

**P0** = MVP must-have; **P1** = MVP if time allows / right after; **P2** = later.

### 8.1 Tenancy & identity
| ID | Requirement | Pri |
|---|---|---|
| T-1 | Self-registration creates a tenant with a system-generated, immutable, globally unique Tenant ID (§5.1). | P0 |
| T-2 | Login with Tenant ID + username + password; generic error messages; lockout and rate limits. | P0 |
| T-3 | Username unique per tenant; company names may repeat. | P0 |
| T-4 | Every API request resolves the tenant from the session; the client never supplies `tenant_id`. | P0 |
| T-5 | Roles: `admin`, `member`. The registering user is admin; admins can promote and demote; the last admin can't be demoted. | P0 |
| T-6 | Invite by email (invitee picks username/password) and direct create with forced password change. | P0 |
| T-7 | Forgot password; forgot Tenant ID (by email). | P0 |
| T-8 | Platform admin can suspend/reactivate a tenant. | P0 |
| T-9 | Email verification for registration. | P1 |
| T-10 | Join request by Tenant ID with admin approval. | P1 |
| T-11 | MFA (TOTP). | P1 |
| T-12 | SSO (OIDC). | P2 |

### 8.2 Connector framework
| ID | Requirement | Pri |
|---|---|---|
| C-1 | Engines + declarative presets (§6.1). Catalog served from the backend; new presets ship without frontend changes. | P0 |
| C-2 | Connection forms are generated from each connector's config schema. | P0 |
| C-3 | Secrets envelope-encrypted per tenant; write-only in the API; never logged or sent to the LLM. | P0 |
| C-4 | Staged "Test connection" with an actionable message per failed stage. | P0 |
| C-5 | Privilege check for SQL sources; warn on write grants. | P0 |
| C-6 | Discovery: SQL/Mongo schema; REST from OpenAPI or manual endpoints; MCP `tools/list`; Jira projects. Refresh on demand and nightly, with drift shown. | P0 |
| C-7 | **Exposure allowlist** (tables/columns, collections, projects, endpoints, MCP tools). Default: nothing exposed. | P0 |
| C-8 | Descriptions/synonyms on tables, columns and tools, fed to the LLM. | P0 |
| C-9 | Per-source access: all members or selected users. | P0 |
| C-10 | Source lifecycle `draft → connected → error → disabled`; periodic health checks. | P0 |
| C-11 | SSRF guard on every customer-supplied host/URL. | P0 |
| C-12 | Static egress IPs shown in every connector form. | P0 |
| C-13 | Custom REST: OpenAPI 3.x import (JSON/YAML, URL or file) → pick operations → tools; or manual endpoint builder (method, path template, params, description) with a "Try it" button. | P0 |
| C-14 | Custom MCP: URL + headers/bearer → `initialize` + `tools/list` → per-tool enable with read-only confirmation → "Try tool". | P0 |
| C-15 | Request-a-connector flow with team notification (email + Slack webhook + admin queue) and status updates to requesters (§6.3). | P0 |
| C-16 | Snowflake/BigQuery cost guards: warehouse/bytes-billed limits per query. | P0 |
| C-17 | OAuth 2.0 authorization-code connect buttons (Atlassian, Google, Slack, GitHub, HubSpot, Salesforce); OAuth for MCP. | P1 |
| C-18 | SSH tunnel transport for DB connectors. | P1 |
| C-19 | On-prem connector agent. | Post-MVP |

### 8.3 Chat & query
| ID | Requirement | Pri |
|---|---|---|
| Q-1 | Conversations: create, rename, delete, list; history persisted per user. | P0 |
| Q-2 | Streaming answers (SSE) with visible steps per tool call. | P0 |
| Q-3 | The LLM may only call tools from the user's accessible, enabled, exposed sources. | P0 |
| Q-4 | All tool arguments are validated in code before execution (SQL validator, Mongo validator, REST param schema, MCP input schema). | P0 |
| Q-5 | Limits: statement timeout 15s, 1,000 rows/items returned, 50 rows sent to the LLM, 6 tool calls per turn. | P0 |
| Q-6 | Answers show source(s), result tables, and the executed query/call (collapsible). | P0 |
| Q-7 | Multiple sources in one turn (e.g. Jira + Postgres); answers combined in text. | P0 |
| Q-8 | No fabrication: if exposed data can't answer, the assistant says so. | P0 |
| Q-9 | Self-correction on SQL/tool errors (max 2 retries). | P0 |
| Q-10 | CSV export of any result. | P0 |
| Q-11 | Source picker in the composer: Auto / specific sources. | P0 |
| Q-12 | Auto-charts for simple time series and category results. | P1 |
| Q-15 | "UNDERSTOOD AS": the agent returns its rewritten interpretation of the question (`interpreted_question`), shown above the answer. | P0 |
| Q-16 | Clarifying questions: the agent may answer with a question plus 2–5 option chips (`clarify` event); clicking one sends it as the next message. | P0 |
| Q-17 | Per-answer timeline (step name + duration) for the Timeline panel; items (issues/PRs/pages) with title, URL and excerpt for the Documents panel. | P0 |
| Q-13 | Thumbs up/down feedback. | P1 |
| Q-14 | Saved questions. | P2 |

### 8.4 Governance & admin
| ID | Requirement | Pri |
|---|---|---|
| G-1 | Audit log (auth events, user changes, source changes, exposure changes, every tool execution). | P0 |
| G-2 | LLM usage per request/tenant/user/conversation with cost estimate. | P0 |
| G-3 | Per-tenant monthly token quota (warn at 80%, stop at 100%); platform override. | P0 |
| G-4 | Per-user chat rate limit (default 20/min). | P0 |
| G-5 | Tenant usage dashboard. | P0 |
| G-6 | Platform Admin Console: tenants (metadata, usage, health), suspend, **Connector Requests queue**, catalog/preset publishing. | P0 |
| G-7 | No result values in application logs. | P0 |
| G-8 | Audit export, retention settings. | P1 |

## 9. Connector UI — detailed spec

> Visual treatment follows [FRONTEND_LOOK.md](FRONTEND_LOOK.md) (strict monochrome). The wireframes below show structure only: status is shown with orb fill states plus words, never colour.

### 9.1 Connectors list (`/connectors`)
```
┌──────────────────────────────────────────────────────────────────────────┐
│ Connectors                                  [Requests (2)] [+ Add]       │
├──────────────────────────────────────────────────────────────────────────┤
│ ● Sales DB          PostgreSQL     Connected   12 tables    synced 2h ago│
│ ● Engineering Jira  Jira           Connected    3 projects  5 tools      │
│ ● Billing API       Custom API     Connected    4 endpoints              │
│ ● Internal MCP      Custom MCP     Connected    6/11 tools enabled       │
│ ▲ Finance           SQL Server     Error: login failed        [Fix]      │
└──────────────────────────────────────────────────────────────────────────┘
```

### 9.2 Catalog (`/connectors/new`)
```
┌──────────────────────────────────────────────────────────────────────────┐
│ Add a connector            [ Search tools…                          ]    │
│ All · Databases · Warehouses · SaaS tools · Files · Custom               │
│                                                                          │
│ [PostgreSQL] [MySQL] [SQL Server] [MongoDB] [Snowflake] [BigQuery]       │
│ [Jira] [CSV/Excel] [Oracle·soon] [Slack·soon] [Salesforce·soon] …        │
│                                                                          │
│ ── Build your own ───────────────────────────────────────────────────    │
│ [Custom REST API]  [Custom MCP server]  [Other SQL database]             │
│                                                                          │
│ ── Can't find your tool? ────────────────────────────────────────────    │
│ Tell us what you use and we'll add it. [Request a connector]             │
└──────────────────────────────────────────────────────────────────────────┘
```
- A search with no matches shows the "Build your own" and "Request" options with the search text pre-filled.
- "Soon" cards open the request form, prefilled.

### 9.3 Connection wizard (shared stepper; step content varies by engine)
```
 ① Connect ── ② Test ── ③ Choose data / tools ── ④ Access ── ⑤ Review
```
| Step | SQL / Document | REST preset (Jira) | Custom REST | Custom MCP |
|---|---|---|---|---|
| ① Connect | Host, port, db, user, password, SSL; egress-IP box; "create read-only user" snippet per dialect | Site URL, email, API token + "how to get a token" | Base URL, auth type and fields, OpenAPI (URL/file) **or** "define manually" | Server URL, auth headers/bearer |
| ② Test | Reachable → TLS → auth → privileges → metadata | Auth check call | Auth check on a chosen endpoint | `initialize` handshake → `tools/list` |
| ③ Choose | Schema tree with checkboxes, hidden columns, PII pre-flags, descriptions | Projects + preset tools to enable | Operations list (GET preselected; POST needs a "read-only" checkbox); edit descriptions; Try it | Tool list with descriptions and input schemas; enable per tool; read-only confirmation; Try tool |
| ④ Access | All members / selected users | same | same | same |
| ⑤ Review | Summary → Save & activate | same | same | same |

### 9.4 Source detail (`/connectors/:id`)
Tabs: **Overview** (status, health, last error) · **Data/Tools** (exposure editor, refresh, drift diff) · **Access** · **Settings** (edit, rotate credentials, disable, delete with typed confirmation) · **Activity** (recent calls).

### 9.5 Requests (`/connectors/requests`)
Tenant view: the tenant's requests with status timeline. Platform view (`/platform/connector-requests`): all requests grouped by tool, request count, tenants, status control, internal notes.

### 9.6 Platform: catalog management (`/platform/catalog`)
List presets with status (`available`, `beta`, `coming_soon`, `hidden`). Presets are YAML files in the repo that ship with each deploy; the console toggles visibility. Online preset editing is P2.

## 10. Non-functional requirements

| Area | Requirement |
|---|---|
| Isolation | App-level tenant context + Postgres RLS on the control plane; CI cross-tenant suite |
| Security | OWASP ASVS L2 target; TLS everywhere; envelope-encrypted secrets; SSRF guard; no secrets in logs or prompts |
| Latency | TTFT ≤ 2s p50; single-tool answer ≤ 8s p50, ≤ 20s p95; multi-tool answer ≤ 30s p95 |
| Limits | 15s statement/call timeout (configurable to 60s); 1,000 rows; 6 tool calls/turn; 5 MB max API response read |
| Availability | 99.5% monthly for the pilot |
| Scale (MVP) | 5 tenants × 50 users × 20 concurrent chats |
| Hosting | **AWS us-east-1**, chosen for the lowest latency to OpenAI's API, the widest service availability and the lowest cost. Multi-AZ DB. Revisit if customers need residency elsewhere. |
| Data to LLM | Full capped results allowed (the MVP pilots are us). The "schema-only" mode stays as a P2 tenant setting for future external customers. |
| Accessibility | WCAG 2.1 AA |
| Browsers | Latest Chrome, Edge, Firefox, Safari |

## 11. Success metrics (internal pilot)

| Metric | Target |
|---|---|
| Registration → first connected source | ≤ 15 min median |
| Registration → first answered question | ≤ 30 min median |
| Connector coverage | Every tool our pilot tenants use is connectable either natively or via Custom REST/MCP/SQL |
| Answer accuracy on eval sets (SQL + Jira + custom API questions) | ≥ 85% at launch, ≥ 90% after tuning |
| Request turnaround (request → preset available) for REST/MCP-based tools | ≤ 5 working days |
| Cross-tenant leakage incidents | **0** |
| Write/side-effecting calls executed on customer systems | **0** (except admin-confirmed MCP tools, which should also be 0 in tests) |
| Security review | No critical/high findings open at launch |

## 12. Release plan (milestones)

| Milestone | Scope | Exit criteria |
|---|---|---|
| **M0 — Foundations** | Repo, CI, Docker Compose (incl. sample customer DBs + mock Jira/REST/MCP servers), registration with Tenant ID, login, users/invites, RLS, audit skeleton, platform console (tenants) | Two self-registered tenants; isolation suite green |
| **M1 — Connector framework + Connector UI + SQL engine** | Engine/preset framework, secrets, SSRF guard, catalog UI, wizard, source detail, SQL engine with Postgres + MySQL, **request-a-connector + team notifications** | Admin connects Postgres in < 15 min; a request reaches Slack |
| **M2 — Chat** | Agent loop, validators, SSE, result tables + query view, multi-tool turns, conversations, usage, quotas | Eval ≥ 85% on demo DB; red-team suite 100% blocked |
| **M3 — Universal connectors** | REST engine + Custom REST (OpenAPI import, manual builder), **Jira + GitHub presets**, MCP engine + Custom MCP, MongoDB, CSV/Excel | Jira questions answered; a custom OpenAPI and a custom MCP server are connected and queried |
| **M4 — More SQL + SaaS betas + hardening** | SQL Server, Snowflake, BigQuery, "Other SQL"; Confluence, Slack, HubSpot, Notion beta presets; security review, load test, monitoring, backups, eval sets | Success metrics instrumented; internal pilot tenants live |
| **M5 — Post-MVP (P1)** | OAuth connect buttons, SaaS presets (Salesforce, Google Sheets, more on request), GraphQL, Oracle/Redshift/ClickHouse/Databricks, SSH tunnel, MFA, email verification, join requests, charts, feedback | Driven by request queue |
| **Later** | On-prem agent, RAG, SSO, write actions with human approval, billing | — |

## 13. Risks & mitigations

| Risk | Mitigation |
|---|---|
| "Connect anything" scope explodes | Engines + presets: new tools are mostly YAML; custom connectors cover the long tail; request queue prioritizes by demand |
| LLM writes wrong SQL/JQL → wrong answers | Show the query and results; descriptions/glossary; eval sets; refuse when unsure; self-correction |
| Custom APIs/MCP tools with side effects | GET-only default; explicit admin read-only confirmation; per-tool enable; full audit of every call |
| Prompt injection via returned data (Jira descriptions, API payloads, MCP results) | Tool results delimited as data; no write tools exist; validation in code; per-call authz |
| Untrusted MCP servers (malicious tool descriptions, huge responses) | Admin-enabled tools only; tool descriptions shown to the admin before enabling; response size/time caps; SSRF guard |
| Warehouse query costs (BigQuery/Snowflake) | Bytes-billed / warehouse-timeout limits; LIMIT clamping; dry-run cost estimate for BigQuery |
| Customer DB unreachable | Egress IPs published; SSH tunnel P1; agent later |
| Open signup abuse | `SIGNUP_MODE=invite_code` switch, IP rate limits, email verification P1 |
| Cost blow-up | Quotas, rate limits, tool-call caps, result token caps |

## 14. Decisions log & open questions

**Decided (2026-11-30):**
- Connector scope: everything, via engines, presets, custom connectors and a request flow.
- Network: assume customers allowlist our egress IPs; on-prem agent is post-MVP.
- Pilots are run by us; no data-sharing or compliance restrictions for the MVP.
- Hosting: AWS us-east-1.
- Auth: self-registration; system-generated Tenant ID; login = Tenant ID + username + password; usernames unique per tenant.

**Still open:**
1. Confirm: usernames unique **per tenant** (current plan) vs. globally?
2. Team notification channel for connector requests: Slack channel and/or email address to use.
3. Is "Persyst" the product name (used for branding and the domain)?
4. Initial per-tenant monthly token quota.

## 15. Glossary

- **Tenant / Tenant ID**: a customer company / its system-generated unique code used at login.
- **Engine**: code that talks to a family of systems (SQL, REST, MCP, Document, Files, GraphQL).
- **Preset**: declarative catalog entry built on an engine (e.g. Jira = REST engine + Jira preset).
- **Source**: one configured connection in a tenant (e.g. "Engineering Jira").
- **Exposure**: the allowlisted subset (tables, columns, projects, endpoints, tools) the AI may use.
- **Tool**: an LLM-callable function generated from a source's exposure.
- **Control plane**: Persyst's own database.
