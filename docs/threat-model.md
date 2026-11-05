# Threat Model (B0 baseline)

| Threat | Defense |
|---|---|
| Cross-tenant retrieval | `tenant_id` taken only from verified JWT + live membership; mandatory filter on every query |
| Role escalation | Roles resolved server-side from DB, never from request payload |
| Metadata tampering | Client cannot set `tenant_id`, `roles`, `clearance` |
| Prompt injection via documents | Retrieved text treated as untrusted; authorization happens outside the LLM |
| Stale permissions | Live membership/role reload per request; `acl_version` checks |
| Existence leakage | Uniform "not found" responses; never return denied titles/counts |
| Cache leakage | Cache key includes tenant + permission-set hash (later phase) |
| Audit tampering | Append-only table + hash chain (`prev_hash`/`entry_hash`) |
| Log leakage | Log identifiers/hashes, never raw tokens, passwords, or chunk text |
| Insider/admin abuse | Tenant-scoped audit reads; auditor role for global views |

Non-goals for B0: SSO/OIDC, ReBAC engine, per-tenant encryption keys.
