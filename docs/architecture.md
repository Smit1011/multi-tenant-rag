# Architecture (B0)

Local, no Docker. PostgreSQL (managed via pgAdmin) + pgvector; teammates connect over LAN by IP.

```
Terminal 1  PostgreSQL 14 (listen_addresses='*', pg_hba LAN subnet)
Terminal 2  uvicorn app.main:app --host 0.0.0.0 --port 8000   (from backend/)
Terminal 3  python -m app.workers.ingestion_worker            (later, B3)
Terminal 4  streamlit run frontend/streamlit_app.py           (later, B6)
```

## Request path (B0)
`RequestIdMiddleware` -> `CORSMiddleware` -> route -> optional DB session
(`async_sessionmaker`, commit/rollback) -> response with `X-Request-ID`.

## Layers
- `app/core`: settings, logging, security (later)
- `app/db`: declarative base, async engine, session factory, health check
- `app/api/v1`: routers (added per phase)
- `app/models`, `app/schemas`, `app/repositories`, `app/services`, `app/workers`

## Decisions
- Identity is always server-side; `tenant_id` never accepted from client input.
- App-level tenant filters first; Postgres RLS added in B4.
- Embedding dimension fixed at **2560** (`EMBEDDING_DIM`), confirmed at B1 gate.
