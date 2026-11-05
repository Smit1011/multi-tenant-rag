# API Decisions (B0)

Base URL: `http://<LAN-IP>:8000`. JSON everywhere. Every response carries `X-Request-ID`.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/` | none | liveness message |
| GET | `/health` | none | app + DB health; 503 when DB unavailable |

Planned (later phases): `/auth/*`, `/tenants/{id}/invites`, `/tenants/{id}/members`,
`/tenants/{id}/groups`, `/documents*`, ACL/policy, `/query`, `/audit*`.

Conventions: tenant identity derived from verified JWT only; uniform error shape
`{"detail": ...}`; no secrets or raw tokens in responses/logs.
