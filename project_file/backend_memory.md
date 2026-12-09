# BACKEND MEMORY — Permission-Aware Multi-Tenant RAG

> Single source of truth for the backend/DB/Streamlit half. Keep under 500 lines.

## 1. One-line pitch
A RAG service where every document chunk carries access metadata; retrieval is filtered by the
user's verified identity/role BEFORE anything reaches the LLM, and every query is written to a
hash-chained, append-only audit log. No cross-tenant or cross-role leakage by design.

## 2. Team split
| Area | Me (backend) | Friend (RAG/LLM) |
|---|---|---|
| API, auth, tenancy, DB, storage, jobs | OWNER | consumes contracts |
| Identity + ACL source of truth | OWNER | applies in retrieval |
| Upload validation, job lifecycle, status API | OWNER | parse/chunk/embed handler |
| Query endpoint, identity, response/audit contract | OWNER | embedding, retrieval, RRF, rerank, Groq, citations |
| Streamlit UI | OWNER | contract support |
| Threat model, integration, e2e tests, release | JOINT | JOINT |

## 3. Locked decisions
- Python **3.10** (keep existing `.venv` / `uv.lock`). No 3.11+ syntax.
- **No Docker.** PostgreSQL installed locally, managed via **pgAdmin**.
- Teammates access the DB/API/Streamlit over the **LAN via IP address** (bind services to 0.0.0.0).
- Embedding dimension **hardcoded `vector(2560)`** now (Qwen3-Embedding-4B default); re-check at B1 gate.
- Auth: Argon2id passwords, **15-minute** tenant-scoped JWT access tokens (strict required claims), SHA-256 hashed rotating refresh tokens with `FOR UPDATE` concurrency safety and family-wide reuse revocation.
- Registration: invite-only + superadmin-invited tenant admin bootstrap (no public self-serve).
- Canonical roles: **`admin`** is the single tenant administrator role (`owner` treated identically for legacy DB enum compatibility); **`member`** is the standard user.
- Document governance: only tenant **`admin`** can upload, update, delete, reprocess documents, manage folders, or edit `document_acl`. Regular **`member`** users query the chatbot and view/download only authorized documents.
- Email: **real SMTP** (Mailtrap/Gmail dev) behind an `EmailProvider` abstraction.
- Tenant isolation: app-level tenant filters + **PostgreSQL `FORCE ROW LEVEL SECURITY`** (`app.current_tenant_id()` fail-closed) + dedicated `rag_platform` session factory (`DATABASE_PLATFORM_URL`) for cross-tenant discovery.
- Audit: append-only + hash-chained.
- Frontend: Streamlit after API contracts stabilise.
- Server-side identity ONLY; never trust client-supplied `tenant_id`.
- Production startup guard: `Settings.validate_production_settings()` blocks `DEBUG=True`, weak/default `JWT_SECRET_KEY`, wildcard CORS `*`, or missing `DATABASE_PLATFORM_URL`.

## 3. Stack
- API: Python 3.10, FastAPI, Uvicorn, Pydantic v2.
- DB: PostgreSQL + pgvector, SQLAlchemy 2.x async, asyncpg, Alembic.
- Auth/security: PyJWT, pwdlib[argon2], python-multipart, email-validator.
- Email: SMTP (aiosmtplib or smtplib-in-thread) via provider abstraction.
- Worker: separate Python process `python -m app.workers.ingestion_worker`.
- Frontend: Streamlit + `httpx`/`requests` API client.
- Quality: pytest, pytest-asyncio, pytest-cov, ruff, httpx (tests).
- RAG side (friend): Qwen3-Embedding-4B (dim 2560), Groq generation, bge-style rerank, RRF hybrid search.

## 4. Local process model (no Docker)
| Terminal | Command |
|---|---|
| 1 | PostgreSQL system service (pgAdmin manages it). Enable `CREATE EXTENSION vector;` |
| 2 | `PYTHONPATH=backend .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000` (from repo root) |
| 3 | `PYTHONPATH=backend .venv/bin/python -m app.workers.ingestion_worker` (from repo root) |
| 4 | `PYTHONPATH=. .venv/bin/streamlit run frontend/app.py --server.port 8501` (from repo root) |

Remote access notes:
- `postgresql.conf`: `listen_addresses = '*'`; `pg_hba.conf`: allow LAN subnet.
- `.env` uses `DATABASE_URL=postgresql+asyncpg://user:pass@<LAN-IP>:5432/multi_tenant_rag`.
- Open firewall ports 5432 / 8000 / 8501 as needed. Use strong DB passwords.

## 4. Architecture flow
INGESTION: upload → validate → store file → insert document + job (202) → worker claims job →
friend's handler parses/chunks/embeds → chunks + ACL written → status ready.

QUERY: JWT auth → live identity resolver (tenant, roles, groups, clearance, acl_version) →
RAG retrieval with ACL prefilter inside DB query → post-retrieval policy re-check →
LLM (friend) → citations → audit event.

## 5. Database tables (ERD)
| Table | Purpose / key columns |
|---|---|
| `tenants` | id, name, slug(uniq), status, timestamps |
| `users` | id, email(uniq), password_hash, full_name, is_active, is_superadmin |
| `tenant_members` | id, tenant_id, user_id, role, clearance, status, joined_at; uniq(tenant_id,user_id) |
| `invites` | id, tenant_id, email?, role, group_id?, token_hash, expires_at(72h), max_uses, used_count, revoked_at, status, invite_type, tenant_name, tenant_slug, created_by, email_status, email_attempts, email_last_error, email_sent_at |
| `refresh_tokens` | id, user_id, tenant_id, token_hash, family_id, expires_at, rotated_at, revoked_at |
| `password_reset_tokens` | id, user_id, token_hash, expires_at, used_at |
| `groups` | id, tenant_id, name, description; uniq(tenant_id,name) |
| `group_members` | id, group_id, user_id, tenant_id; uniq(group_id,user_id) |
| `folders` | id, tenant_id, parent_id(self), name, path, sensitivity, created_by |
| `documents` | id, tenant_id, folder_id, title, filename, mime_type, size_bytes, sha256, storage_path, sensitivity, owner_id, status, acl_version |
| `document_acl` | id, document_id, tenant_id, principal_type(user/role/group), principal_id, permission(allow/deny) |
| `chunks` | id, document_id, tenant_id, chunk_index, page, section, content, content_hash, embedding vector(2560), allowed_roles[], allowed_groups[], allowed_users[], denied_users[], sensitivity, acl_version |
| `ingestion_jobs` | id, document_id, tenant_id, status, attempts, max_attempts, lease_expires_at, last_error, idempotency_key, payload jsonb |
| `embedding_meta` | model, dimension, metric, precision (source of truth for dim) |
| `audit_log` | id, tenant_id, user_id, event_type, request_id, ip, metadata jsonb, prev_hash, entry_hash, created_at (append-only) |

Indexes: tenant_id everywhere; GIN on ACL arrays; (tenant_id, document_id) on chunks;
HNSW/IVFFlat on embedding; audit (tenant_id, user_id, created_at).

## 5. Roles & access model (RBAC + groups + sensitivity)
- Tenant roles: **`admin`** (canonical tenant admin; legacy `owner` mapped identically) and **`member`**.
- Groups: e.g. HR, Finance, Engineering; soft-deleted groups (`deleted_at IS NOT NULL`) are excluded during ACL matching.
- Clearance: numeric/tier (`0=public < 1=internal < 2=confidential < 3=restricted`), enforced fail-closed before any ACL allow or role grant.
- Sensitivity: strictest inheritance across folder ancestor hierarchy (`get_effective_folder_sensitivity`) applied on folder create/update, document create/update, policy evaluation, and chunk ingestion.
- ACL principal types: `user`, `role` (deterministic `uuid5` role IDs + UUID strings), `group`. Grants: `allow` / `deny`.
- Precedence: null identity / cross-tenant / inactive user or membership (`inactive`, `pending`) denied first → clearance check → explicit **deny wins** (overrides `admin`/`owner` and `document.owner_id`) → explicit allow / `admin` fallback → **default-deny**.
- `acl_version` increments and `_DOCUMENT_ACL_CACHE` invalidates on every ACL or sensitivity/folder change, with audit events (`document.acl_updated`, `document.acl_deleted`).
- ACL principals must always belong to the same active tenant (validated server-side).
- RAG retrieval (`services/retrieval.py`): SQL + `PolicyEvaluator` pre-filtering runs strictly **before** reranking, context assembly, and LLM generation, followed by a post-retrieval TOCTOU recheck (`recheck_authorized_chunks` + `build_authorized_citations`) before returning chunks.

## 6. Invite-based registration flow
1. Tenant admin (or superadmin for `tenant_admin` invites) creates invite (role=`owner`/`admin`/`member`, optional email, validated same-tenant non-deleted `group_id`, max_uses, expiry=72h).
2. Backend generates `secrets.token_urlsafe(32)`; stores only **SHA-256(token)**, commits, logs `invite.created`, and dispatches email asynchronously via `dispatch_invite_email_task` (`BackgroundTasks`, isolated DB session, bounded retries `email_max_retries`, explicit `smtp_start_tls` / `smtp_use_tls` / `smtp_timeout_seconds`, updating `email_status`/`email_attempts`/`email_sent_at` + `invite.email_sent`/`invite.email_failed` audit).
3. Resend endpoints (`POST /tenants/{id}/invites/{invite_id}/resend`, `POST /platform/tenant-admins/invites/{invite_id}/resend`) rotate `token_hash`, reset `email_status="pending"`, log `invite.resent`, and re-dispatch.
4. Invitee opens link → preview endpoint validates token/expiry/uses (marking expired invites + logging `invite.expired`).
5. Accept endpoint (transactional, `FOR UPDATE` row lock): enforces email binding, creates user if new, creates membership, deduplicates and adds `GroupMember` if `group_id` set, consumes invite, issues access + refresh tokens.
Rules: random tokens, hash at rest, optional email bind, revocable (`invite.revoked`), usage limits, prevent replay + concurrent double consumption, HTML-escaped email templates, never log raw tokens.

## 7. Supported file types (ingestion)
- PDF, DOCX, Markdown (.md), plain text (.txt). Allowlist + MIME sniffing + size limit.
- Reject others; sanitize filenames; store under generated IDs.

## 8. Storage layout & R2 Readiness
- Provider-independent `StorageBackend` + `get_storage_backend()` factory (`STORAGE_PROVIDER=local` default; `STORAGE_PROVIDER=r2` ready via `boto3` + `R2_ACCOUNT_ID`/`R2_ACCESS_KEY_ID`/`R2_SECRET_ACCESS_KEY`/`R2_BUCKET_NAME`/`R2_ENDPOINT_URL`).
- Object key format stored in `documents.storage_path`:
```
{tenant_uuid}/{document_uuid}/{document_uuid}.{ext}
```
- Local root: `storage/{tenant_uuid}/{document_uuid}/{document_uuid}.{ext}` (relative to repo root `multi-tenant-rag/`).
- Strict 3-segment UUID key validation on all operations, atomic no-overwrite writes (`os.link`), orphaned-object cleanup on duplicate/DB failure, post-commit deletion (`after_commit`/`after_rollback`), `asyncio.to_thread()` offloading for sync storage I/O, `StreamingResponse` downloads, worker temp-file materialization/cleanup (`prepare_document_for_rag`), and dry-run/idempotent `backend/scripts/migrate_local_to_r2.py`.

## 9. API surface (implemented in B0-B2)
| Area | Endpoints |
|---|---|
| Auth | POST /auth/login, /auth/refresh, /auth/logout, /auth/switch-tenant, /auth/password/forgot, /auth/password/reset, /auth/password/reset/confirm, /auth/password/change; GET /auth/me |
| Invites | POST /platform/tenant-admins/invite (superadmin), GET /platform/tenant-admins/invites, POST /platform/tenant-admins/invites/{id}/resend; POST /tenants/{id}/invites, GET /tenants/{id}/invites, POST /tenants/{id}/invites/{id}/resend, DELETE /tenants/{id}/invites/{id}; GET /tenants/auth/invites/{token}, POST /tenants/auth/invites/accept |
| Members/groups | GET/PATCH/DELETE /tenants/{id}/members; CRUD /tenants/{id}/groups + members |
| Documents | POST/GET /documents; GET/PATCH/DELETE /documents/{id}; /status; /download; /reprocess |
| ACL/policy | document ACL + folder policy CRUD; membership/group updates; policy version |
| Query | POST /query (identity server-side; RAG via internal service contract) |
| Audit | GET /audit; GET /audit/{event_id}; POST /audit/verify |
| Platform (superadmin) | GET /platform/tenants, GET /platform/tenants/{id}, PATCH /platform/tenants/{id}, DELETE /platform/tenants/{id} |

**Removed:** `POST /auth/register-tenant` (public self-serve registration) — tenants now created only via superadmin-invited tenant_admin flow.

## 10. Shared contracts with friend (freeze at J0/J1/J2/J3)
1. Identity context: user_id, tenant_id, roles[], groups[], clearance, membership_status, acl_version, permission_version.
2. Job payload: document_id, tenant_id, storage_ref, mime, sensitivity, acl_source, status, retry.
3. Chunk persistence: chunk_id, document_id, tenant_id, page/section, content_hash, embedding[2560], effective ACL fields, acl_version.
4. Policy truth table: sensitivity ranks, role/group/user allow, explicit deny, inheritance.
5. Query response: answer, cited chunk IDs, source metadata, request_id.
6. Audit event: filter applied, retrieved/blocked chunk ids, model, latency, answer hash, prev_hash/entry_hash.

## 11. My implementation phases
- B0 (3–4d): repo structure, config, async DB, logging, request-ID, /health, ruff/pytest, decision docs.
- B1 (5–7d): all models, Alembic migration (vector 2560), fixtures; **gate: friend approves chunk schema**.
- B2 (7–10d): Argon2id, JWT, bootstrap, login/switch, refresh rotation/reuse, invites + SMTP, live identity, members/groups, **superadmin + private tenant creation**.
- B3 (6–8d): upload+storage, document APIs, durable jobs (FOR UPDATE SKIP LOCKED), worker skeleton, retries.
- B4 (5–7d): ACL/policy source of truth, truth-table tests, RLS + transaction-local tenant + pool leakage tests.
- B5 (5–7d): audit schema, hash chain, verify endpoint, admin APIs, limits/pagination.
- B6 (7–10d): Streamlit login/upload/status/chat/admin/audit, API client, token safety, smoke tests.
- B7 (5–8d): security test suite, runbook, OpenAPI, release candidate.
MVP = B0–B5 + canary tests. Total ~9–12 weeks solo.

## 12. Streamlit pages (`frontend/`)
- Login / Reset Password (`auth_view.py`; direct `?invite_token=...` links open registration directly).
- Dashboard & Tenant Switch (`dashboard_view.py`, `components/sidebar.py`).
- Documents (`documents_view.py`, `bulk_import.py`): single upload with Allowed Departments / auto-match ACL, Option B Bulk Import (`.zip` + `documents_acl_map.json` with `ApiClient.pooled()` + `ThreadPoolExecutor(max_workers=BULK_IMPORT_WORKERS)` default `3`, Level 0 shared across departments, Level 1–3 dept-only), folder management (cascading soft-delete), download, and Department/Member ACL dropdowns.
- Chat (`chat_view.py`): query + citations/source metadata (ready for `feat/rag-module`).
- Admin & Platform (`admin_view.py`, `platform_view.py`): members (with department column), departments (1 active dept per user per tenant), invites, and superadmin tenant management.
- Audit viewer (`audit_view.py` / admin-gated).
Rules: server-side authz only; UI hiding is cosmetic; never expose refresh tokens in browser state/logs.

## 13. Security tests (definition of done)
Canary strings per tenant/role; cross-tenant matrix; role matrix; JWT tamper/expiry/forged tenant_id;
invite replay + race; refresh reuse; mid-session revocation; upload traversal/MIME/size;
RLS under async pooling; layer-3 alarm (break prefilter on purpose); audit chain tamper.

## 14. Repo structure
```
backend/
  alembic/ alembic.ini
  app/
    main.py
    core/        config, security, logging, rate_limit
    db/          base, engine, safety, session
    models/      ORM (13 models)
    schemas/     Pydantic (auth, invite, document, document_acl, folder, rag, etc.)
    repositories/ tenant-scoped data access (user, invite, tenant, member, document, job)
    api/v1/      auth, invites, platform, platform_stats, tenants, groups, group_members, documents, folders, document_acl, query, audit
    services/    identity, invite, email, storage, document, audit, policy, retrieval
    workers/     ingestion_worker.py (startup role guard, tenant-scoped RLS job claim, safe retries, live ACL/sensitivity chunk inheritance)
    cli/         superadmin.py (bootstrap)
    middleware/
    audit/
frontend/        app.py, api_client.py, bulk_import.py, config.py, state.py, components/, views/
storage/         active local document storage (gitignored; see note on previously tracked files)
tests/           unit, integration, security, test_b6_frontend_smoke.py
project_file/    backend_memory.md (this file), DATABASE_DESIGN.md
```

## 15. Risks / watch-outs
- Embedding dim mismatch (confirm with friend; migration uses 2560).
- RLS + async pool context bleed (SET LOCAL per transaction; test).
- LAN exposure of Postgres (strong password, pg_hba subnet, firewall).
- Contract drift with friend (freeze + version contracts).
- Streamlit token safety.
- Scope creep — ship MVP first.
- **Resolved issue**: `asyncpg` session cleanup race (`InterfaceError: another operation in progress`) under `BaseHTTPMiddleware` (`RequestIdMiddleware` + `SlowAPIMiddleware`) was resolved by converting `RequestIdMiddleware` to a pure ASGI middleware, switching to `SlowAPIASGIMiddleware`, and running `log_audit_event` inline in the caller's transaction.

## 16. Status

- B0 COMPLETE: settings, async DB layer, logging + request-ID middleware, app factory, CORS, DB-backed `/health`, ruff/pytest config, `.env.example`, docs, 7 passing tests.
- B1 COMPLETE: SQLAlchemy models, Alembic migrations, pgvector `Vector(2560)`, health endpoint verified.
- B2 COMPLETE: Argon2id, JWT access + rotating refresh tokens, superadmin bootstrap, login/switch-tenant, invite flow, live identity resolver, members/groups CRUD, async audit logging, rate limiting, email provider abstraction.
- B3 COMPLETE: upload + storage, document APIs, durable jobs (`FOR UPDATE SKIP LOCKED`), worker skeleton, retries.
- B4 COMPLETE: PostgreSQL RLS & `FORCE ROW LEVEL SECURITY` verified (46 policies on 12 tenant-scoped tables, fail-closed `app.current_tenant_id()`, NULL-tenant invites restricted to `rag_platform`); `db/safety.py` & `alembic/env.py` test-DB guards (`multi_tenant_rag_test`); `platform_engine` / `platform_session_factory` (`rag_platform`); transaction-local `set_tenant_context` ordering; ACL/policy engine (`PolicyEvaluator`: deny-overrides-allow, default-deny, tenant isolation, active membership, ancestor folder sensitivity inheritance, clearance checks, deterministic role/group matching, owner/admin cannot override explicit deny); `acl_version` + cache invalidation; `RetrievalService` pre-rerank/pre-LLM ACL filtering + post-retrieval TOCTOU recheck; and all 80 issues (Sections A–G in `resources/issues.md`) completed and verified via unit tests and live pgAdmin RLS checks.
- B5 COMPLETE / HARDENED: append-only hash-chained audit logging (`document.uploaded`, `document.updated`, `document.downloaded`, `document.reprocessed`, `document.deleted`, `document.acl_updated`, `document.acl_deleted`, `token.reuse_detected`, `user.password_changed`, `user.password_reset_confirmed`), admin-only document/folder/ACL endpoints, ACL-filtered `list_documents` pagination & batch folder lookup, pure ASGI `RequestIdMiddleware` + `SlowAPIASGIMiddleware` (resolving `asyncpg` cleanup race), `pwdlib` Argon2id alignment, 15-min access tokens, rotating hashed refresh tokens, production config startup validation, tenant-scoped worker with `rolsuper`/`rolbypassrls` guard, safe retries, chunk metadata inheritance, cascading soft-delete cleanup, **invite email delivery & workflow hardening** (`b5a1c2d3e4f5`), and **Stage 1–2.2 Cloudflare R2 storage abstraction** (`STORAGE_PROVIDER=local` active default, `R2StorageBackend` + `migrate_local_to_r2.py` ready).
- B6 & HANDOFF COMPLETE (merged `feature/backend-auth` into `main` at `27b14f1`):
  - **Streamlit Frontend (`frontend/`):** Complete B6 UI + `ApiClient.pooled()` connection pooling + concurrent streaming Option B Bulk Import (`BULK_IMPORT_WORKERS=3`), single-upload department auto-ACL, Department/Member ACL dropdowns, and streamlined Sign In (`Login` + `Reset Password`, with `?invite_token=...` link support).
  - **Backend RLS & Lifecycle Fixes:** Replaced `db.commit()` + `db.refresh()` with `db.flush()` in `groups.py` and `group_members.py` (preventing `InvalidRequestError` under transaction-local `app.tenant_id` RLS); enforced one active department per user per tenant (`409 Conflict`); populated `full_name`/`email`/`department` in member listings; updated `delete_folder` to cascade soft-delete subfolders and active documents via `DocumentService.delete_document`.
  - **Cleanup & Config Sync:** Removed unused debug/reset scripts (`backend/check_db.py`, `clean_db.py`, `debug_db*.py`, `reset_db*.py`), empty `backend/docs/` & `backend/tests/`, `docs/`, `test_failures.txt`, and stale `backend/storage/`; synced `.env` and `.env.example` (`REDIS_URL`, `DATABASE_MIGRATION_URL`, `SMTP_START_TLS=true`, `FRONTEND_*_TIMEOUT`, `BULK_IMPORT_WORKERS`).
  - **RAG Handoff Status:** Core backend work is complete and on `main` for colleague's `feat/rag-module` integration (parsing, chunking, `Qwen3-Embedding-4B` vectors, retrieval, and LLM answering in `ingestion_worker.py` and `query.py`). Remaining optional infra/polish items: Redis running (or `REDIS_URL=memory://` for single-process local dev in `rate_limit.py`), `STORAGE_PROVIDER=r2` cutover when ready, multi-worker ACL cache if scaling `--workers > 1`, and untracking legacy `storage/` files (`git rm -r --cached storage`).
- Database targets (`192.168.2.231:5432`, PostgreSQL `14.24`):
  - `multi_tenant_rag_candidate` (at `b5a1c2d3e4f5`): **Intended new main database** (not yet cut over; DSN switch requires readiness checks + explicit user approval).
    - Hardening completed in pgAdmin: revoked `PUBLIC` `CONNECT`/`TEMP` (granted `CONNECT` only to `rag_app`, `rag_migrate`, `rag_platform`; `rag_test` has no `CONNECT`); revoked all on `alembic_version` from `rag_app`/`rag_platform`; revoked all public table/sequence grants from `rag_test` and cleared default privileges (`postgres`→`rag_app`, `rag_migrate`→`rag_test`); revoked all on `audit_log` from `rag_platform` and `UPDATE/DELETE/TRUNCATE` on `audit_log` from `rag_app`/`rag_test`.
    - Schema/runtime verified: 16 tables owned by `rag_migrate`, 46 RLS policies across 12 tenant-scoped tables (`FORCE ROW LEVEL SECURITY`), `plpgsql` + `vector`, `chunks.embedding` `vector(2560)` (no vector index yet — colleague's retrieval/indexing scope), `embedding_meta` (`Qwen3-Embedding-4B`, 2560, cosine, float32). Runtime `rag_app` check confirmed `row_security_active` = `true` and `COUNT(*)` = `0` on `documents`/`chunks` with NULL tenant context (fail-closed). `tenants` is currently empty (no positive/cross-tenant data in candidate; do not insert test data without explicit approval).
    - Remaining readiness before cutover: RLS + pool-leakage integration tests on `multi_tenant_rag_test`, disposable migration reproducibility check, backend smoke/security tests, worker DB role check, backup/recovery rehearsal, and explicit cutover approval.
  - `multi_tenant_rag_test` (at `b5a1c2d3e4f5`): **ONLY approved test/migration target** (enforced by `db/safety.py`, `alembic/env.py`, and `tests/conftest.py`).
  - `multi_tenant_rag` (damaged legacy DB): **DO NOT touch/modify.**
  - `multi_tenant_rag_recovery_test` (at `2003f85dee3f`): **PRESERVE, read-only.**
- Verification status:
  - Live PostgreSQL (`multi_tenant_rag_test` with `rag_test` + `TEST_DATABASE_PLATFORM_URL` as `rag_platform`): `../.venv/bin/pytest ../tests/test_invites.py ../tests/test_platform.py ../tests/test_invite_email_workflow.py -v --tb=short -x` → **53 passed, 1 warning in 7.94s**.
  - Unit suites (storage, mocked R2, worker prep/cleanup, migration utility, connection cleanup, document service B5 unit tests with `--noconftest`): **72 passed in 2.11s**.
  - Live-DB document/worker/auth-token run (`../.venv/bin/pytest ../tests/test_r2_storage.py ../tests/test_storage.py ../tests/test_document_service.py ../tests/test_documents.py ../tests/test_ingestion_worker.py ../tests/test_auth_tokens.py -v --tb=short`) pending execution from host with access to `192.168.2.231:5432`.

## 17. Test Suite & Verification

### Historical test coverage (not current sign-off)

The following 171-test result was reported before the B4 database-isolation incident. It must not be treated as proof that the current branch or database is healthy.

| Test File | Historical tests | Historical status |
|---|---:|---|
| `test_auth.py` | 27 | Passed |
| `test_invites.py` | 26 | Passed |
| `test_platform.py` | 20 | Passed |
| `test_documents.py` | 29 | Passed |
| `test_document_service.py` | 18 | Passed |
| `test_storage.py` | 22 | Passed |
| `test_ingestion_worker.py` | 17 | Passed |
| `test_health.py` | 4 | Passed |
| `test_settings.py` | 3 | Passed |
| **Total** | **171** | **Historical report only** |

### Critical test-safety rule

- `tests/conftest.py` was identified as calling `drop_all()` and `create_all()` in a session-scoped fixture. This can destroy/recreate the schema if its engine points at the development database.
- `backend/clean_db.py`, `backend/reset_db.py`, and `backend/reset_db3.py` were identified as potentially destructive scripts. Never execute them against the development database.
- Before running pytest, inspect all fixtures, test settings, environment loading, and database URLs.
- Destructive test setup is permitted only against a separately provisioned, explicitly named disposable test database (for example `multi_tenant_rag_test`), with a hard guard that checks the database name and refuses any other target.
- Do not silently fall back from a test database URL to `DATABASE_URL` or the development database URL.
- Do not run the full test suite until this isolation guard is implemented and verified.
- RLS integration tests must connect as a non-owner, non-superuser role such as `rag_test`, with no `BYPASSRLS` and no membership in `rag_migrate` or `rag_platform`.
- Test tenant context through the centralized transaction-local helper (e.g. `set_tenant_context()`), not ad hoc session-level settings.
- Use real PostgreSQL for RLS and connection-pool isolation tests; SQLite and mocked sessions do not verify PostgreSQL RLS.

### Required verification before B4 sign-off

1. Verify the exact database name, server address, port, and database role for app, migration, test, and platform connections.
2. Confirm test setup cannot connect destructively to `multi_tenant_rag`.
3. Recover the development schema only after a verified backup and a recovery rehearsal on a disposable database.
4. Confirm the migration chain creates all expected tables from an empty disposable database.
5. Verify RLS and FORCE RLS catalog flags and effective policies on every intended tenant-protected table.
6. Verify Tenant A cannot read or write Tenant B rows; missing tenant context denies access.
7. Verify NULL-tenant platform invites are inaccessible to ordinary app/test roles.
8. Verify app/test roles cannot `SET ROLE` to `rag_platform` and cannot bypass RLS.
9. Verify transaction-local tenant context does not leak across pooled connections after commit, rollback, exceptions, or cancellation.
10. Run the full suite only against its designated test database and record the exact command, database target, and pytest summary.

### Test commands

Do not run these until test database isolation has been verified:

```bash
# Run all tests (only after confirming the test DB guard)
python -m pytest tests/ -v

# Run a specific test file (only with safe test DB configuration)
python -m pytest tests/test_auth.py -v

# Run with coverage (only with safe test DB configuration)
python -m pytest tests/ --cov=app --cov-report=term-missing
```

## 18. Database roles, RLS and recovery safety

### Intended role separation

| Role | Purpose | Required security posture |
|---|---|---|
| `rag_migrate` | Alembic/schema migrations and table ownership | Dedicated migration credentials; never used by normal app requests or RLS tests |
| `rag_app` | Normal API and worker runtime | No superuser, no `BYPASSRLS`, no table ownership, no membership/ability to `SET ROLE` to privileged roles |
| `rag_test` | PostgreSQL RLS integration tests | No superuser, no `BYPASSRLS`, no table ownership, no membership/ability to `SET ROLE` to `rag_migrate` or `rag_platform` |
| `rag_platform` | Narrowly scoped platform-level operations that genuinely require RLS bypass | Highly protected separate credentials and pool; `BYPASSRLS` is extremely privileged; never reachable by ordinary tenant request data |

`FORCE ROW LEVEL SECURITY` subjects the table owner to RLS during ordinary access, but superusers and roles with `BYPASSRLS` still bypass RLS. Verify actual role attributes and membership in PostgreSQL; do not infer them from configuration names.

### Database incident guardrails

- Protected targets on `192.168.2.231:5432`: `multi_tenant_rag_candidate` (intended new main DB) and `multi_tenant_rag` (damaged legacy DB, do not modify). Preserve `multi_tenant_rag_recovery_test` as read-only.
- Tests, reset scripts, `drop_all()`, destructive `create_all()`, `DROP SCHEMA ... CASCADE`, `TRUNCATE`, and destructive migrations must never run against `multi_tenant_rag_candidate` or `multi_tenant_rag`. Use `multi_tenant_rag_test` for integration tests after verifying test safety.
- Back up before any recovery/cutover attempt, preserve backups separately, and verify readability.
- `alembic_version` alone does not prove that application tables exist. Do not use `alembic stamp` to conceal mismatches; rehearse migrations on a disposable DB first.
- The user executes SQL in pgAdmin; never claim a DB change was performed unless the user confirms it. Require explicit user approval before changing `multi_tenant_rag_candidate` state, roles/grants, migration revisions, or switching the application DSN to `multi_tenant_rag_candidate`.

### Known destructive or high-risk code locations (inspect before execution)

- `tests/conftest.py` — guarded via `require_test_database` (verifies `alembic_version` and `pgvector`; uses rolled-back `db` as `rag_test`, `platform_db` via `TEST_DATABASE_PLATFORM_URL` as `rag_platform`, and routes background email sessions to test sessions).
- *(Removed from repo)* `backend/clean_db.py`, `backend/reset_db.py`, and `backend/reset_db3.py` were deleted during pre-merge cleanup.

