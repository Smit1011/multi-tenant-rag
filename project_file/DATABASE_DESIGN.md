# Database Design — Multi-Tenant RAG

> Reference for RAG team (chunk storage, retrieval, embeddings). Generated from SQLAlchemy models + Alembic migrations.

---

## Overview

| Database | `multi_tenant_rag` |
|---|---|
| Extension | `pgvector` (required) |
| Role | `rag_app` (owner) |
| Embedding dimension | **2560** (Qwen3-Embedding-4B) |
| Vector index | **IVFFlat** (HNSW not supported >2000 dims) — created manually after data load |

---

## Table of Contents

1. [Core Tables](#1-core-tables)
2. [Auth & Invite Tables](#2-auth--invite-tables)
3. [Document & Storage Tables](#3-document--storage-tables)
4. [RAG Core Tables](#4-rag-core-tables-chunks--embeddings)
5. [Job & Audit Tables](#5-job--audit-tables)
6. [Enums](#6-enums)
7. [Key Indexes](#7-key-indexes)
8. [RAG-Specific Notes](#8-rag-specific-notes)

---

## 1. Core Tables

### `tenants`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `name` | VARCHAR(255) | NOT NULL |
| `slug` | VARCHAR(100) | UNIQUE, NOT NULL |
| `status` | tenant_status | NOT NULL DEFAULT 'active' |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `updated_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `deleted_at` | TIMESTAMPTZ | NULL (soft delete) |

### `users`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `email` | VARCHAR(320) | UNIQUE, NOT NULL |
| `password_hash` | VARCHAR(255) | NOT NULL (Argon2id) |
| `full_name` | VARCHAR(255) | NULL |
| `is_active` | BOOLEAN | NOT NULL DEFAULT true |
| `is_superadmin` | BOOLEAN | NOT NULL DEFAULT false |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `updated_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `deleted_at` | TIMESTAMPTZ | NULL |

### `tenant_members`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `user_id` | UUID | FK → users.id CASCADE |
| `role` | member_role | NOT NULL DEFAULT 'member' |
| `clearance` | INTEGER | NOT NULL DEFAULT 0 (0=public..3=restricted) |
| `status` | member_status | NOT NULL DEFAULT 'active' |
| `joined_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `deleted_at` | TIMESTAMPTZ | NULL |
| **Unique** | `(tenant_id, user_id)` | |

### `groups`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `name` | VARCHAR(100) | NOT NULL |
| `description` | VARCHAR(500) | NULL |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `updated_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `deleted_at` | TIMESTAMPTZ | NULL |
| **Unique** | `(tenant_id, name)` | |

### `group_members`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `group_id` | UUID | FK → groups.id CASCADE |
| `user_id` | UUID | FK → users.id CASCADE |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| **Unique** | `(group_id, user_id)` | |

---

## 2. Auth & Invite Tables

### `invites`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `tenant_id` | UUID | FK → tenants.id CASCADE (NULL for tenant_admin) |
| `email` | VARCHAR(320) | NULL |
| `role` | VARCHAR(50) | NOT NULL DEFAULT 'member' |
| `group_id` | UUID | FK → groups.id SET NULL |
| `token_hash` | VARCHAR(64) | UNIQUE, NOT NULL (SHA-256) |
| `expires_at` | TIMESTAMPTZ | NOT NULL |
| `max_uses` | INTEGER | NOT NULL DEFAULT 1 |
| `used_count` | INTEGER | NOT NULL DEFAULT 0 |
| `revoked_at` | TIMESTAMPTZ | NULL |
| `status` | invite_status | NOT NULL DEFAULT 'pending' |
| `invite_type` | invite_type | NOT NULL DEFAULT 'member' |
| `tenant_name` | VARCHAR(255) | NULL (for tenant_admin) |
| `tenant_slug` | VARCHAR(100) | NULL (for tenant_admin) |
| `created_by` | UUID | FK → users.id SET NULL |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

**Key**: `invite_type = 'tenant_admin'` → `tenant_id` is NULL until accepted; `tenant_name`/`tenant_slug` used to create tenant on accept.

### `refresh_tokens`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `user_id` | UUID | FK → users.id CASCADE |
| `tenant_id` | UUID | FK → tenants.id CASCADE (system tenant for superadmin) |
| `token_hash` | VARCHAR(64) | UNIQUE, NOT NULL (SHA-256) |
| `family_id` | UUID | NOT NULL (rotation family) |
| `expires_at` | TIMESTAMPTZ | NOT NULL |
| `rotated_at` | TIMESTAMPTZ | NULL |
| `revoked_at` | TIMESTAMPTZ | NULL |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

**Rotation**: On refresh, old token marked `rotated_at` + `revoked_at`, new token with new `family_id` created. Reuse detection revokes entire family.

### `password_reset_tokens`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `user_id` | UUID | FK → users.id CASCADE |
| `token_hash` | VARCHAR(64) | UNIQUE, NOT NULL |
| `expires_at` | TIMESTAMPTZ | NOT NULL |
| `used_at` | TIMESTAMPTZ | NULL |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

---

## 3. Document & Storage Tables

### `folders`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `parent_id` | UUID | FK → folders.id CASCADE (self-ref) |
| `name` | VARCHAR(255) | NOT NULL |
| `path` | VARCHAR(1000) | NOT NULL (full path) |
| `sensitivity` | INTEGER | NOT NULL DEFAULT 0 (0..3) |
| `created_by` | UUID | FK → users.id SET NULL |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `updated_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `deleted_at` | TIMESTAMPTZ | NULL |

### `documents`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `folder_id` | UUID | FK → folders.id SET NULL |
| `title` | VARCHAR(500) | NOT NULL |
| `filename` | VARCHAR(500) | NOT NULL |
| `mime_type` | VARCHAR(100) | NOT NULL |
| `size_bytes` | BIGINT | NOT NULL |
| `sha256` | VARCHAR(64) | NOT NULL (dedup) |
| `storage_path` | VARCHAR(1000) | NOT NULL |
| `sensitivity` | INTEGER | NOT NULL DEFAULT 0 (0..3) |
| `owner_id` | UUID | FK → users.id SET NULL |
| `status` | document_status | NOT NULL DEFAULT 'pending' |
| `acl_version` | INTEGER | NOT NULL DEFAULT 1 |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `updated_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `deleted_at` | TIMESTAMPTZ | NULL |

### `document_acl`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `document_id` | UUID | FK → documents.id CASCADE |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `principal_type` | acl_principal_type | NOT NULL (user/role/group) |
| `principal_id` | UUID | NOT NULL |
| `permission` | acl_permission | NOT NULL DEFAULT 'allow' |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

**Precedence**: explicit DENY > tenant match > ALLOW by user/group/role. Sensitivity ≤ member clearance.

---

## 4. RAG Core Tables (Chunks & Embeddings)

### `chunks` — **Primary table for RAG**
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `document_id` | UUID | FK → documents.id CASCADE |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `chunk_index` | INTEGER | NOT NULL (order within document) |
| `page` | INTEGER | NULL |
| `section` | VARCHAR(500) | NULL |
| `content` | TEXT | NOT NULL |
| `content_hash` | VARCHAR(64) | NOT NULL (dedup) |
| `embedding` | **VECTOR(2560)** | NOT NULL |
| `allowed_roles` | TEXT[] | NOT NULL DEFAULT '{}' |
| `allowed_groups` | UUID[] | NOT NULL DEFAULT '{}' |
| `allowed_users` | UUID[] | NOT NULL DEFAULT '{}' |
| `denied_users` | UUID[] | NOT NULL DEFAULT '{}' |
| `sensitivity` | INTEGER | NOT NULL DEFAULT 0 (0..3) |
| `acl_version` | INTEGER | NOT NULL DEFAULT 1 |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

**Effective ACL for retrieval**:
```
ALLOW if:
  (user_id IN allowed_users) OR
  (role IN allowed_roles) OR
  (group_id IN allowed_groups)
AND NOT (user_id IN denied_users)
AND sensitivity <= user_clearance
AND tenant_id matches
```

### `embedding_meta` — Single source of truth
| Column | Type | Constraints |
|---|---|---|
| `model` | VARCHAR(100) | PK |
| `dimension` | INTEGER | NOT NULL (2560) |
| `metric` | VARCHAR(50) | NOT NULL DEFAULT 'cosine' |
| `precision` | VARCHAR(50) | NOT NULL DEFAULT 'float32' |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `updated_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

**Current row**: `('Qwen3-Embedding-4B', 2560, 'cosine', 'float32')`

---

## 5. Job & Audit Tables

### `ingestion_jobs`
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `document_id` | UUID | FK → documents.id CASCADE |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `status` | job_status | NOT NULL DEFAULT 'queued' |
| `attempts` | INTEGER | NOT NULL DEFAULT 0 |
| `max_attempts` | INTEGER | NOT NULL DEFAULT 3 |
| `lease_expires_at` | TIMESTAMPTZ | NULL (FOR UPDATE SKIP LOCKED) |
| `last_error` | VARCHAR(2000) | NULL |
| `idempotency_key` | VARCHAR(100) | UNIQUE, NOT NULL |
| `payload` | JSONB | NOT NULL DEFAULT '{}' |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |
| `updated_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

### `audit_log` — Hash-chained, append-only
| Column | Type | Constraints |
|---|---|---|
| `id` | UUID | PK |
| `tenant_id` | UUID | FK → tenants.id CASCADE |
| `user_id` | UUID | FK → users.id SET NULL |
| `event_type` | VARCHAR(100) | NOT NULL |
| `request_id` | UUID | NOT NULL |
| `ip` | VARCHAR(45) | NULL |
| `metadata` | JSONB | NOT NULL DEFAULT '{}' |
| `prev_hash` | VARCHAR(64) | NULL (hash of previous entry) |
| `entry_hash` | VARCHAR(64) | NOT NULL (SHA-256 of entry) |
| `created_at` | TIMESTAMPTZ | NOT NULL DEFAULT now() |

**Chain verification**: `entry_hash = SHA256(tenant_id || user_id || event_type || request_id || ip || metadata || prev_hash)`

---

## 6. Enums

| Enum | Values |
|---|---|
| `tenant_status` | active, suspended, deleted |
| `member_role` | owner, admin, member |
| `member_status` | active, inactive, pending |
| `invite_status` | pending, accepted, revoked, expired |
| `invite_type` | member, tenant_admin |
| `document_status` | pending, processing, ready, failed, deleted |
| `acl_principal_type` | user, role, group |
| `acl_permission` | allow, deny |
| `job_status` | queued, processing, completed, failed, cancelled |

---

## 7. Key Indexes

| Table | Index | Purpose |
|---|---|---|
| `chunks` | `(tenant_id, document_id)` | Tenant-scoped document lookup |
| `chunks` | `(tenant_id, document_id, chunk_index)` | Ordered chunk retrieval |
| `chunks` | `embedding` **IVFFlat (vector_cosine_ops, lists=100)** | **ANN search** — create after data load |
| `chunks` | `allowed_roles` **GIN** | ACL filtering |
| `chunks` | `allowed_groups` **GIN** | ACL filtering |
| `chunks` | `allowed_users` **GIN** | ACL filtering |
| `chunks` | `denied_users` **GIN** | ACL filtering |
| `audit_log` | `(tenant_id, user_id, created_at)` | Tenant audit trail |
| `audit_log` | `(tenant_id, event_type, created_at)` | Event-type queries |
| `invites` | `(invite_type, tenant_id)` | Tenant_admin invite listing |
| `refresh_tokens` | `(user_id, family_id, revoked_at)` | Rotation lookup |
| `tenants` | `(status, deleted_at)` | Active tenant listing |

---

## 8. RAG-Specific Notes

### Embedding Dimension
- **Hardcoded 2560** in migration + `embedding_meta` table
- Change requires migration + re-embedding all chunks

### Vector Index
```sql
-- Run AFTER data load (HNSW not supported >2000 dims)
CREATE INDEX ix_chunks_embedding_ivfflat ON chunks
USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);
```

### ACL Filtering in Retrieval
```sql
-- Example: Filter chunks for user with clearance=2, roles=['member'], groups=['grp1']
SELECT * FROM chunks
WHERE tenant_id = '...'
  AND sensitivity <= 2
  AND (
    'member' = ANY(allowed_roles)
    OR 'grp1'::uuid = ANY(allowed_groups)
    OR 'user-uuid'::uuid = ANY(allowed_users)
  )
  AND 'user-uuid'::uuid != ALL(denied_users)
  AND deleted_at IS NULL;
```

### Chunk Metadata for Citations
Return these fields for citation display:
- `chunk_id`, `document_id`, `chunk_index`, `page`, `section`, `content` (truncated), `content_hash`

### Multi-Tenancy Enforcement
- **Every query MUST include `tenant_id`** from authenticated identity
- No cross-tenant leakage by design (FK + app-level filters)

### Ingestion Contract (RAG Worker)
Worker receives job payload:
```json
{
  "document_id": "uuid",
  "tenant_id": "uuid",
  "storage_path": "backend/storage/...",
  "mime_type": "application/pdf",
  "sensitivity": 1,
  "acl_source": { "allowed_roles": [], "allowed_groups": [], "allowed_users": [], "denied_users": [] }
}
```
Worker writes to `chunks` with computed embeddings + effective ACL arrays.

---

## Quick Reference for RAG Team

| Need | Table/Column |
|---|---|
| Store embeddings | `chunks.embedding VECTOR(2560)` |
| Filter by tenant | `chunks.tenant_id` |
| ACL pre-filter | `chunks.allowed_roles/groups/users`, `denied_users` |
| Sensitivity check | `chunks.sensitivity` ≤ user clearance |
| Citation metadata | `chunk_id`, `document_id`, `chunk_index`, `page`, `section`, `content` |
| Embedding model info | `embedding_meta` (single row) |
| Document status | `documents.status` (ready/failed) |
| Idempotent ingestion | `ingestion_jobs.idempotency_key` |

---

*Generated from SQLAlchemy models + Alembic migrations. Update when schema changes.*