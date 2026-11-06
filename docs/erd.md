# Database ERD (target)

`tenants` -> `tenant_members` <- `users`
`tenants` -> `invites`, `groups`, `folders`, `audit_log`
`groups` -> `group_members` <- `users`
`users` -> `refresh_tokens`, `password_reset_tokens`
`folders` -> `documents` <- `users` (owner)
`documents` -> `document_acl`, `chunks`, `ingestion_jobs`
`chunks.embedding` = `vector(2560)`

Statuses: document `pending|processing|ready|failed`; job
`queued|running|succeeded|failed|dead`.

Constraints: unique `(tenant_id, user_id)` on membership, `(tenant_id, name)` on groups,
`(group_id, user_id)` on group members, unique email/slug. Indexes on every `tenant_id`,
`(tenant_id, document_id)` on chunks, GIN on ACL arrays, HNSW on embeddings.

Full column list: see `project_file/PROJECT_MEMORY.md`.
