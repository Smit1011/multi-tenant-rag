# PROJECT MEMORY — Permission-Aware Multi-Tenant RAG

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
- Auth: Argon2id passwords, short-lived tenant-scoped JWT access tokens, hashed rotating refresh tokens.
- Registration: invite-only + first-owner tenant bootstrap.
- Email: **real SMTP** (Mailtrap/Gmail dev) behind an `EmailProvider` abstraction.
- Tenant isolation: app-level tenant filters first; **Postgres RLS added in B4**.
- Audit: append-only + hash-chained.
- Frontend: Streamlit after API contracts stabilise.
- Server-side identity ONLY; never trust client-supplied `tenant_id`.

## 4. Stack
- API: Python 3.10, FastAPI, Uvicorn, Pydantic v2.
- DB: PostgreSQL + pgvector, SQLAlchemy 2.x async, asyncpg, Alembic.
- Auth/security: PyJWT, pwdlib[argon2], python-multipart, email-validator.
- Email: SMTP (aiosmtplib or smtplib-in-thread) via provider abstraction.
- Worker: separate Python process `python -m app.workers.ingestion_worker`.
- Frontend: Streamlit + `httpx`/`requests` API client.
- Quality: pytest, pytest-asyncio, pytest-cov, ruff, httpx (tests).
- RAG side (friend): Qwen3-Embedding-4B (dim 2560), Groq generation, bge-style rerank, RRF hybrid search.

## 5. Local process model (no Docker)
| Terminal | Command |
|---|---|
| 1 | PostgreSQL system service (pgAdmin manages it). Enable `CREATE EXTENSION vector;` |
| 2 | `uvicorn app.main:app --reload --host 0.0.0.0 --port 8000` (run from `backend/`) |
| 3 | `python -m app.workers.ingestion_worker` (from `backend/`) |
| 4 | `streamlit run frontend/streamlit_app.py --server.address 0.0.0.0` (from repo root) |

Remote access notes:
- `postgresql.conf`: `listen_addresses = '*'`; `pg_hba.conf`: allow LAN subnet.
- `.env` uses `DATABASE_URL=postgresql+asyncpg://user:pass@<LAN-IP>:5432/multi_tenant_rag`.
- Open firewall ports 5432 / 8000 / 8501 as needed. Use strong DB passwords.

## 6. Architecture flow
INGESTION: upload → validate → store file → insert document + job (202) → worker claims job →
friend's handler parses/chunks/embeds → chunks + ACL written → status ready.

QUERY: JWT auth → live identity resolver (tenant, roles, groups, clearance, acl_version) →
RAG retrieval with ACL prefilter inside DB query → post-retrieval policy re-check →
LLM (friend) → citations → audit event.

## 7. Database tables (ERD)
| Table | Purpose / key columns |
|---|---|
| `tenants` | id, name, slug(uniq), status, timestamps |
| `users` | id, email(uniq), password_hash, full_name, is_active |
| `tenant_members` | id, tenant_id, user_id, role, clearance, status, joined_at; uniq(tenant_id,user_id) |
| `invites` | id, tenant_id, email?, role, group_id?, token_hash, expires_at(72h), max_uses, used_count, revoked_at, created_by |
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

## 8. Roles & access model (RBAC + groups + sensitivity)
- Tenant roles: `owner`, `admin`, `member` (minimum). Role determines admin capabilities.
- Groups: e.g. HR, Finance, Engineering; membership grants doc access by group ACL.
- Clearance: numeric/tier (e.g. public < internal < confidential < restricted).
- Sensitivity: per folder/document, inherited by chunks (strictest applies).
- ACL principal types: `user`, `role`, `group`. Grants: `allow` / `deny`.
- Precedence: explicit **deny wins**; then tenant must match (always required); then allow by
  user/group/role; sensitivity may not exceed member clearance.
- `acl_version` increments on permission change; downstream chunk metadata refresh is a hook.
- ACL principals must always belong to the same tenant (validated server-side).

## 9. Invite-based registration flow
1. Tenant admin creates invite (role, optional email, max_uses, expiry=72h).
2. Backend generates `secrets.token_urlsafe(32)`; stores only **SHA-256(token)**.
3. Sends invitation email (real SMTP) with URL containing raw token.
4. Invitee opens link → preview endpoint validates token/expiry/uses/email binding.
5. Accept endpoint (transactional): create user if new, create membership, consume invite,
   issue access + refresh tokens.
Rules: random tokens, hash at rest, optional email bind, revocable, usage limits, prevent
replay + concurrent double consumption, never log raw tokens.

## 10. Supported file types (ingestion)
- PDF, DOCX, Markdown (.md), plain text (.txt). Allowlist + MIME sniffing + size limit.
- Reject others; sanitize filenames; store under generated IDs.

## 11. Storage layout
```
backend/storage/{tenant_id}/{document_id}/{generated_filename}
```
Prevent path traversal and public access; cleanup orphaned files on failure.

## 12. API surface (planned)
| Area | Endpoints |
|---|---|
| Auth | POST /auth/register-tenant, /auth/login, /auth/refresh, /auth/logout, /auth/switch-tenant; GET /auth/me |
| Invites | POST /tenants/{id}/invites; GET /auth/invites/{token}; POST /auth/invites/accept; list/revoke |
| Members/groups | GET/PATCH/DELETE /tenants/{id}/members; CRUD /tenants/{id}/groups + members |
| Documents | POST/GET /documents; GET/PATCH/DELETE /documents/{id}; /status; /download; /reprocess |
| ACL/policy | document ACL + folder policy CRUD; membership/group updates; policy version |
| Query | POST /query (identity server-side; RAG via internal service contract) |
| Audit | GET /audit; GET /audit/{event_id}; POST /audit/verify |

## 13. Shared contracts with friend (freeze at J0/J1/J2/J3)
1. Identity context: user_id, tenant_id, roles[], groups[], clearance, membership_status, acl_version, permission_version.
2. Job payload: document_id, tenant_id, storage_ref, mime, sensitivity, acl_source, status, retry.
3. Chunk persistence: chunk_id, document_id, tenant_id, page/section, content_hash, embedding[2560], effective ACL fields, acl_version.
4. Policy truth table: sensitivity ranks, role/group/user allow, explicit deny, inheritance.
5. Query response: answer, cited chunk IDs, source metadata, request_id.
6. Audit event: filter applied, retrieved/blocked chunk ids, model, latency, answer hash, prev_hash/entry_hash.

## 14. My implementation phases
- B0 (3–4d): repo structure, config, async DB, logging, request-ID, /health, ruff/pytest, decision docs.
- B1 (5–7d): all models, Alembic migration (vector 2560), fixtures; **gate: friend approves chunk schema**.
- B2 (7–10d): Argon2id, JWT, bootstrap, login/switch, refresh rotation/reuse, invites + SMTP, live identity, members/groups.
- B3 (6–8d): upload+storage, document APIs, durable jobs (FOR UPDATE SKIP LOCKED), worker skeleton, retries.
- B4 (5–7d): ACL/policy source of truth, truth-table tests, RLS + transaction-local tenant + pool leakage tests.
- B5 (5–7d): audit schema, hash chain, verify endpoint, admin APIs, limits/pagination.
- B6 (7–10d): Streamlit login/upload/status/chat/admin/audit, API client, token safety, smoke tests.
- B7 (5–8d): security test suite, runbook, OpenAPI, release candidate.
MVP = B0–B5 + canary tests. Total ~9–12 weeks solo.

## 15. Streamlit pages
- Login / invite accept / logout / tenant switch.
- Dashboard.
- Documents: upload, list, ingestion status, authorized download.
- Chat: query + citations/source metadata.
- Admin: members, groups, invites, document ACLs.
- Audit viewer (permission-gated).
Rules: server-side authz only; UI hiding is cosmetic; never expose refresh tokens in browser state/logs.

## 16. Security tests (definition of done)
Canary strings per tenant/role; cross-tenant matrix; role matrix; JWT tamper/expiry/forged tenant_id;
invite replay + race; refresh reuse; mid-session revocation; upload traversal/MIME/size;
RLS under async pooling; layer-3 alarm (break prefilter on purpose); audit chain tamper.

## 17. Repo structure
```
backend/
  alembic/ alembic.ini
  app/
    main.py
    core/        config, security, logging
    db/          base, engine, session
    models/      ORM
    schemas/     Pydantic
    repositories/ tenant-scoped data access
    api/v1/      auth, invites, members, groups, documents, acl, query, audit
    services/    identity, invite, email, storage, jobs, audit, policy
    workers/     ingestion_worker.py
    middleware/
    audit/
  storage/
frontend/        streamlit_app.py, pages/, api_client.py
tests/           unit, integration, security
docs/            threat-model, architecture, erd, api, decisions
project_file/    PROJECT_MEMORY.md (this file)
```

## 18. Risks / watch-outs
- Embedding dim mismatch (confirm with friend; migration uses 2560).
- RLS + async pool context bleed (SET LOCAL per transaction; test).
- LAN exposure of Postgres (strong password, pg_hba subnet, firewall).
- Contract drift with friend (freeze + version contracts).
- Streamlit token safety.
- Scope creep — ship MVP first.

## 19. Status
- B0 COMPLETE: settings, async DB layer, logging + request-ID middleware, app factory,
  CORS, DB-backed `/health`, ruff/pytest config, `.env.example`, docs, 7 passing tests.
- Verified locally: `/` -> 200 with `X-Request-ID`; `/health` -> 503 until DB is provisioned.
- Pending user action: create role `rag_app` + DB `multi_tenant_rag` + `CREATE EXTENSION vector`,
  configure LAN (`listen_addresses`, `pg_hba.conf`), create repo-root `.env`.
- Next action: B1 — ORM models + Alembic initial migration (`Vector(2560)`).
