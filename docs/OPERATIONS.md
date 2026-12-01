# Persyst operations runbook

Backups, keys, restore drills, monitoring, log retention and incident response for the MVP
deployment (AWS us-east-1, ECS Fargate, RDS Postgres, ElastiCache, S3, KMS; see
ARCHITECTURE.md §11). Items marked **GAP** need code or infrastructure that doesn't exist yet.

## 1. What holds state

| Store | Contents | Sensitivity | Backup |
|---|---|---|---|
| RDS Postgres `persyst` (control plane) | tenants, users, sessions, sources (secrets envelope-encrypted), exposure, conversations/messages, `tool_executions` (result rows AES-GCM encrypted per tenant), `llm_usage`, audit log, `tenant_keys` (wrapped DEKs) | High: the only copy of everything | Automated snapshots + PITR (§2) |
| KMS CMK / `PERSYST_MASTER_KEY` | Key-encryption key that wraps every tenant DEK | Critical: losing it makes every secret and stored result unreadable | Never exported; §3 |
| S3 (planned) `tenants/{tenant_id}/files/{source_id}/…` | Uploaded CSV/Excel (customer data) and the SPA build | High | Versioning + SSE-KMS |
| Local disk `PERSYST_FILES_STORAGE_DIR` (today) | Uploaded files, keyed by tenant_id/source_id (`LocalFileStore`) | High | **GAP:** not durable on Fargate. Move to S3 (`FileStore` has one implementation today) before any customer uploads in a deployed env |
| ElastiCache Redis (planned) | Rate limits, caches, keys prefixed `t:{tenant_id}:` | Low, rebuildable | None needed |
| Secrets Manager | LLM API key, JWT secret, DB role passwords, master key (until KMS) | Critical | AWS-managed |

Customer systems (their DBs/APIs) are never written to and never backed up by us.

## 2. Database backups

- **RDS automated backups**: retention **14 days** (ARCHITECTURE says 7–14; use the maximum for
  the pilot), PITR enabled (5-minute granularity), Multi-AZ, storage encrypted with the RDS KMS key.
- **Manual snapshot** before every migration (`alembic upgrade`) and before risky ops; name
  `persyst-pre-<migration>-<date>`; keep 90 days.
- **Cross-region copy**: weekly snapshot copied to us-west-2 (encrypted with a key in that region)
  so a region loss is survivable. Optional for the pilot; required before paying customers.
- **Deletion protection** on the instance; final snapshot on delete.
- Roles: restores bring back the three roles (`persyst_owner`, `persyst_app`, `persyst_platform`)
  because they live in the cluster; the passwords stay in Secrets Manager.

### Restore drill (quarterly; record the date and timings in the ops log)

1. Restore the latest PITR point to a **new** instance `persyst-restore-<date>` in an isolated
   security group (never overwrite prod).
2. Run the app against it in a scratch ECS task with **the same KEK** (same KMS key / master key),
   `PERSYST_LLM_PROVIDER=disabled`, no outbound network to customers.
3. Verify: `GET /api/v1/readyz` is up; `uv run alembic current` matches head; row counts of
   `tenants`, `users`, `data_sources`, `messages`, `tool_executions` are within expected deltas;
   a staff login works; decrypting one source secret works (the "Test connection" path, but with
   network blocked we only need the decrypt step to succeed, i.e. no `DecryptionError` in logs);
   opening one stored result works (proves `tenant_keys` + KEK + `result_enc` line up).
4. Run the cross-tenant isolation suite read-only against the copy (`tests/test_isolation.py`
   uses its own DB, so instead: log in as two tenants and confirm neither sees the other's data).
5. Note RTO (time to a serving instance) and RPO (PITR gap). Targets: RTO 2 h, RPO 5 min.
6. Delete the restore instance.

**Restoring prod** (real incident): restore to a new instance, verify as above, then repoint
`PERSYST_DATABASE_URL`/`_MIGRATION_URL`/`_PLATFORM_DATABASE_URL` and redeploy. Expect lost writes
after the restore point: sessions (users re-login), messages, usage rows.

## 3. Keys

### Today: `PERSYST_MASTER_KEY` (`key_provider=local`)

- 32 random bytes, base64. It wraps each tenant's DEK (`tenant_keys.wrapped_dek`); the DEK encrypts
  source secrets and stored result rows. `tenant_keys.key_id` stores a non-reversible fingerprint
  of the KEK that wrapped it.
- Store only in Secrets Manager; inject into ECS as a secret env var. Never in `.env` outside dev,
  never in logs, never in images.
- **Losing it = losing every source secret and every stored result.** Keep a sealed offline copy
  (two-person rule) until KMS replaces it.

### Planned: AWS KMS (`key_provider=aws_kms`)

- **GAP:** `build_key_provider` raises `NotImplementedError` for `aws_kms`. Needed: a
  `KmsKeyProvider` (`wrap` = `kms:Encrypt`/`GenerateDataKey` with an encryption context of
  `tenant_id`; `unwrap` = `kms:Decrypt`), plus IAM limited to that key for the api/worker roles.
- KMS CMK settings: automatic annual rotation on (KMS keeps old backing keys, so old wraps still
  decrypt with no code change), key policy denying `ScheduleKeyDeletion` to everyone but a
  break-glass role, deletion window 30 days, CloudTrail alarms on `Disable*`/`ScheduleKeyDeletion`.

### Rotating `PERSYST_MASTER_KEY` (KEK rotation)

Because ciphertexts are encrypted with DEKs, a KEK rotation only needs to **re-wrap the DEKs**
(`tenant_keys.wrapped_dek` + `key_id`); no secret or result blob changes.

- **GAP: there is no rotation code.** `LocalKeyProvider` holds exactly one key, and nothing
  re-wraps rows. To build (small): a `scripts/rotate_master_key.py` that, as `persyst_owner`,
  reads every `tenant_keys` row, unwraps with the old key, wraps with the new key, updates
  `wrapped_dek`/`key_id`/`key_provider` in one transaction, and verifies by unwrapping again;
  and a provider that accepts `PERSYST_MASTER_KEY_PREVIOUS` and picks the key by the row's
  `key_id` so the deploy can roll without downtime.
- Procedure once it exists: generate the new key (`python -c "from app.core.crypto import
  generate_master_key as g; print(g())"`), put it in Secrets Manager as the new value and the old
  one as `..._PREVIOUS`, deploy, run the script, confirm zero rows with the old `key_id`, remove
  `_PREVIOUS`, deploy. Take a manual DB snapshot first and keep the old key sealed until the
  snapshot ages out of retention (old snapshots need the old key).
- The DEK cache (`DekCache`) lives in process memory; a deploy clears it.

### Rotating tenant DEKs

- Schema supports it (`tenant_keys.version`, `active`; blobs carry the key version), but
  **GAP:** nothing creates version 2 or re-encrypts old blobs. Only needed after a suspected DEK
  exposure; until built, the response is to rotate the affected tenant's *customer* credentials
  (their DB/API passwords) and re-enter them.

### Other secrets

- `PERSYST_JWT_SECRET`: rotate by replacing it and redeploying; every session is invalidated
  (users log in again). No dual-key support (**GAP**, acceptable for the pilot).
- LLM API key: rotate in the provider console, update Secrets Manager, redeploy.
- DB role passwords: `ALTER ROLE … PASSWORD`, update Secrets Manager, redeploy.

## 4. Monitoring

- **Liveness** `GET /api/v1/healthz`: process up (ECS container health check).
- **Readiness** `GET /api/v1/readyz`: `SELECT 1` on the control-plane DB plus whether an LLM
  provider is configured (config only; no call to the provider). DB down → 503 (ALB target
  health). LLM not configured → 200 `"degraded"`: everything but chat works.
- **Metrics** `GET /api/v1/metrics` (Prometheus text), only with `PERSYST_METRICS_ENABLED=true`,
  otherwise 404. Block `/api/v1/metrics` at CloudFront/ALB for the public, and scrape from inside
  the VPC. Per-process in-memory registry (`app/core/metrics.py`), so scrape each task. Labels
  never carry tenant ids/names, queries, hosts or values:
  - `persyst_http_requests_total{method,route,status}` and
    `persyst_http_request_duration_seconds{method,route}` (route = template, e.g.
    `/sources/{source_id}`; streams are timed until the body ends)
  - `persyst_chat_turns_total{status}` (complete / clarify / refused / error / cancelled)
  - `persyst_tool_executions_total{engine,status}`, `persyst_tool_execution_duration_seconds{engine}`
  - `persyst_tool_rejections_total{engine,code}`: validator blocks (hidden column, write
    attempt, …). A spike can mean a prompt-injection attempt or a bad prompt release.
  - `persyst_llm_tokens_total{model,direction}`
  - `persyst_connector_tests_total{engine,outcome}`
- Suggested alerts: 5xx rate > 2 % for 5 min; readyz failing on any task; chat p95 > 60 s;
  `chat_turns_total{status="error"}` > 10 % of turns over 15 min; sudden rise of
  `tool_rejections_total`; tokens/hour above 3× the 7-day baseline (cost).
- Success metrics (PRD §11) per tenant come from the DB (`messages`, `tool_executions`,
  `llm_usage`, audit log) via the usage page and platform console, not from Prometheus labels.
- **Quality**: `uv run python -m evals.run` (real model; accuracy on demo_shop ≥ 85 % and red-team
  100 %) before every prompt or model change, and nightly once CI has a key. Reports go to
  `backend/evals/reports/` (gitignored).
- **Load**: `uv run python scripts/load_test.py` (see its docstring), demo provider only.

## 5. Logs

- JSON logs (`PERSYST_LOG_JSON=true`) to CloudWatch, one access line per request with
  `request_id`, method, path, status, duration. The structlog scrubber redacts keys containing
  password/secret/token/authorization/cookie/csrf/api_key/rows/result. No result values, no
  queries' results, no secrets in logs (invariants 7 and 9). Concrete paths contain resource
  UUIDs but no tenant names.
- Retention: application logs **30 days**; ALB/CloudFront access logs **90 days** in S3;
  CloudTrail **1 year**; the in-DB `audit_events` table follows the DB (kept indefinitely for
  the pilot, at least 1 year later).
- Conversations and stored results: kept until the tenant's `retention_days` setting purges them.
  **GAP:** the `retention_purge` worker job is not built yet; nothing is purged today.

## 6. Incident checklist: suspected cross-tenant leak

Treat as Sev-1 from the first report until disproved.

1. **Contain** (first 30 min)
   - If the vector is unknown or ongoing, put the API into maintenance (scale the api service to
     0 or block `/api/*` at CloudFront with a static page). Correctness over availability.
   - If narrowed to one feature (e.g. a connector engine or chat), disable it: set the affected
     sources to disabled, or `PERSYST_LLM_PROVIDER=disabled` for chat.
   - Revoke sessions of the accounts involved (rotate `PERSYST_JWT_SECRET` if broad).
2. **Preserve evidence**: take a manual RDS snapshot now; export CloudWatch logs for the window;
   note the deploy/git SHA that was live; do not delete or "fix" rows in prod.
3. **Scope** (as `persyst_owner`, read-only queries on the snapshot copy where possible)
   - Who saw what: `tool_executions` (message → conversation → tenant), `messages`,
     `audit_events` for the reported user/time window. Check that every row's `tenant_id` matches
     the conversation's tenant.
   - Recent changes touching invariants 1, 2 and 10: RLS policies (`\d+` / `pg_policies`: every
     tenant table must have `ENABLE` + `FORCE`), the app role is not owner and lacks BYPASSRLS,
     SECURITY DEFINER functions, cache/pool keys, file paths.
   - Run `uv run pytest -q tests/test_isolation.py` on the deployed SHA.
4. **Fix and verify**: patch, add a regression test to the isolation suite, review, deploy;
   re-run the isolation suite and the eval red-team set.
5. **Notify**: affected tenants' admins (company name + Tenant ID only in internal tickets; no
   data in Slack/email), within the timelines our terms promise; internal post-mortem within 5
   business days (timeline, root cause, which invariant failed, follow-ups).
6. **Rotate** anything that may have been exposed: if source secrets could have been read, ask
   the affected tenants to rotate their customer credentials; consider DEK/KEK rotation (§3).

## 7. Routine checklist

- Weekly: glance at alerts, eval report trend, RDS free storage, failed connector tests.
- Before a migration: manual snapshot, `alembic upgrade` from a one-off ECS task as `persyst_owner`.
- Quarterly: restore drill (§2), review IAM/KMS key policies, dependency updates.
