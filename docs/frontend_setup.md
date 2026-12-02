# B6 — Streamlit Frontend Setup & Run Guide

## 1. Prerequisites

Ensure the project virtual environment has `streamlit` and `httpx` installed:

```bash
cd /home/smitsangani/Multi-tenant-rag/multi-tenant-rag
uv sync
```

*(If installing without `uv`, run `.venv/bin/pip install "streamlit>=1.40.0" "httpx>=0.28.1"`.)*

---

## 2. Configuration

In `.env` (see `.env.example`):

```env
API_BASE_URL=http://localhost:8000
CORS_ORIGINS=http://localhost:8501
FRONTEND_URL=http://localhost:8501
```

If accessing from another machine on the LAN, set `API_BASE_URL`, `CORS_ORIGINS`, and `FRONTEND_URL` to the appropriate host/IPs.

---

## 3. Running Locally (3 Terminals)

1. **FastAPI Backend**:
   ```bash
   cd /home/smitsangani/Multi-tenant-rag/multi-tenant-rag/backend
   ../.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```

2. **Ingestion Worker**:
   ```bash
   cd /home/smitsangani/Multi-tenant-rag/multi-tenant-rag/backend
   ../.venv/bin/python -m app.workers.ingestion_worker
   ```

3. **Streamlit Frontend**:
   ```bash
   cd /home/smitsangani/Multi-tenant-rag/multi-tenant-rag
   .venv/bin/streamlit run frontend/app.py --server.port 8501
   ```

---

## 4. Role Capabilities in the UI

All authorization is enforced server-side by FastAPI; the UI hides unavailable controls only for usability:

- **`superadmin`**: Accesses **Platform Admin** (`/platform/stats`, `/platform/tenants`, `/platform/tenant-admins/invite`) and **Account**. Cannot access tenant documents or RAG chat (`403` on backend).
- **`owner` / `admin`**: Accesses **Dashboard**, **Documents** (upload, metadata, folders, reprocess, delete, ACLs, download), **Chat** (`/query` + citations), **Administration** (members, groups, invites, audit logs, hash-chain verification), and **Account**.
- **`member`**: Accesses **Dashboard**, **Documents** (read-only list, ingestion status, authorized download), **Chat** (`/query` + citations), and **Account**. Upload/ACL/admin endpoints return `403` if called directly.

---

## 5. Running Frontend Smoke Tests

Unit tests (mocked HTTP transport, no database required):

```bash
cd /home/smitsangani/Multi-tenant-rag/multi-tenant-rag/backend
../.venv/bin/pytest ../tests/test_b6_frontend_smoke.py -v
```

Opt-in live API smoke test (requires FastAPI running at `API_BASE_URL` and test credentials):

```bash
RUN_E2E=1 E2E_ADMIN_EMAIL=admin@example.com E2E_ADMIN_PASSWORD=... \
  ../.venv/bin/pytest ../tests/test_b6_frontend_smoke.py -v
```
