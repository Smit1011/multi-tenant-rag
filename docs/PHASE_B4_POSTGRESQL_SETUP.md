# Phase B4 PostgreSQL Setup Guide

This document describes the exact PostgreSQL commands and configuration needed to deploy the Phase B4 security controls in production.

---

## 1. Database Role Architecture

### Required Roles

```sql
-- 1. Migration/schema owner (runs migrations, owns tables)
CREATE ROLE rag_migrate WITH LOGIN PASSWORD 'strong_password_here';
GRANT CREATE ON DATABASE multi_tenant_rag TO rag_migrate;
GRANT USAGE ON SCHEMA public TO rag_migrate;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO rag_migrate;

-- 2. Application runtime role (NO table ownership, NO BYPASSRLS)
CREATE ROLE rag_app WITH LOGIN PASSWORD 'strong_password_here';
GRANT USAGE ON SCHEMA public TO rag_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO rag_app;
GRANT USAGE ON SCHEMA app TO rag_app;
GRANT EXECUTE ON FUNCTION app.current_tenant_id() TO rag_app;
GRANT EXECUTE ON FUNCTION app.has_tenant_context() TO rag_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_app;

-- 3. Read-only/reporting role (optional)
CREATE ROLE rag_readonly WITH LOGIN PASSWORD 'strong_password_here';
GRANT USAGE ON SCHEMA public TO rag_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO rag_readonly;
GRANT USAGE ON SCHEMA app TO rag_readonly;
GRANT EXECUTE ON FUNCTION app.current_tenant_id() TO rag_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO rag_readonly;
```

### Critical: Role Separation
- **rag_migrate**: Runs `alembic upgrade`, owns all tables
- **rag_app**: Application runtime, **does NOT own tables**, **does NOT have BYPASSRLS**
- This separation ensures `FORCE ROW LEVEL SECURITY` is enforced

---

## 2. Schema and Functions

### App Schema
```sql
CREATE SCHEMA IF NOT EXISTS app;
GRANT USAGE ON SCHEMA app TO PUBLIC;
```

### Tenant Context Functions
```sql
-- Get current tenant ID from transaction-local setting
CREATE OR REPLACE FUNCTION app.current_tenant_id()
RETURNS uuid AS $$
SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid
$$ LANGUAGE sql STABLE PARALLEL SAFE;

-- Check if tenant context is set
CREATE OR REPLACE FUNCTION app.has_tenant_context()
RETURNS boolean AS $$
SELECT current_setting('app.tenant_id', true) IS NOT NULL
   AND current_setting('app.tenant_id', true) <> ''
$$ LANGUAGE sql STABLE PARALLEL SAFE;

-- Grant execute to application roles
GRANT EXECUTE ON FUNCTION app.current_tenant_id() TO rag_app, rag_readonly;
GRANT EXECUTE ON FUNCTION app.has_tenant_context() TO rag_app, rag_readonly;
```

---

## 3. Row-Level Security Policies

### Enable RLS on All Tenant-Owned Tables

```sql
-- Core tables
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;

ALTER TABLE tenant_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_members FORCE ROW LEVEL SECURITY;

ALTER TABLE groups ENABLE ROW LEVEL SECURITY;
ALTER TABLE groups FORCE ROW LEVEL SECURITY;

ALTER TABLE group_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE group_members FORCE ROW LEVEL SECURITY;

ALTER TABLE folders ENABLE ROW LEVEL SECURITY;
ALTER TABLE folders FORCE ROW LEVEL SECURITY;

ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;

ALTER TABLE document_acl ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_acl FORCE ROW LEVEL SECURITY;

ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks FORCE ROW LEVEL SECURITY;

ALTER TABLE invites ENABLE ROW LEVEL SECURITY;
ALTER TABLE invites FORCE ROW LEVEL SECURITY;

ALTER TABLE ingestion_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_jobs FORCE ROW LEVEL SECURITY;

ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log FORCE ROW LEVEL SECURITY;

ALTER TABLE refresh_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE refresh_tokens FORCE ROW LEVEL SECURITY;

-- password_reset_tokens NOT protected (no tenant_id column)
-- Protected via user_id -> tenant_members relationship
```

### Standard Policy Template (per table)

```sql
-- SELECT
CREATE POLICY table_select_policy ON table_name
FOR SELECT USING (tenant_id = app.current_tenant_id());

-- INSERT
CREATE POLICY table_insert_policy ON table_name
FOR INSERT WITH CHECK (tenant_id = app.current_tenant_id());

-- UPDATE
CREATE POLICY table_update_policy ON table_name
FOR UPDATE USING (tenant_id = app.current_tenant_id())
WITH CHECK (tenant_id = app.current_tenant_id());

-- DELETE
CREATE POLICY table_delete_policy ON table_name
FOR DELETE USING (tenant_id = app.current_tenant_id());
```

### Special Cases

#### Tenants Table (uses `id` not `tenant_id`)
```sql
CREATE POLICY tenants_select_policy ON tenants
FOR SELECT USING (id = app.current_tenant_id() OR app.current_tenant_id() IS NULL);

CREATE POLICY tenants_insert_policy ON tenants
FOR INSERT WITH CHECK (id = app.current_tenant_id() OR app.current_tenant_id() IS NULL);

CREATE POLICY tenants_update_policy ON tenants
FOR UPDATE USING (id = app.current_tenant_id() OR app.current_tenant_id() IS NULL)
WITH CHECK (id = app.current_tenant_id() OR app.current_tenant_id() IS NULL);

CREATE POLICY tenants_delete_policy ON tenants
FOR DELETE USING (id = app.current_tenant_id() OR app.current_tenant_id() IS NULL);
```

#### Invites Table (nullable tenant_id for tenant_admin)
```sql
CREATE POLICY invites_select_policy ON invites
FOR SELECT USING (tenant_id = app.current_tenant_id() OR tenant_id IS NULL);

CREATE POLICY invites_insert_policy ON invites
FOR INSERT WITH CHECK (tenant_id = app.current_tenant_id() OR tenant_id IS NULL);

CREATE POLICY invites_update_policy ON invites
FOR UPDATE USING (tenant_id = app.current_tenant_id() OR tenant_id IS NULL)
WITH CHECK (tenant_id = app.current_tenant_id() OR tenant_id IS NULL);

CREATE POLICY invites_delete_policy ON invites
FOR DELETE USING (tenant_id = app.current_tenant_id() OR tenant_id IS NULL);
```

#### Audit Log (append-only, no UPDATE/DELETE policies)
```sql
CREATE POLICY audit_log_select_policy ON audit_log
FOR SELECT USING (tenant_id = app.current_tenant_id());

CREATE POLICY audit_log_insert_policy ON audit_log
FOR INSERT WITH CHECK (tenant_id = app.current_tenant_id());
-- NO UPDATE/DELETE policies - append only
```

---

## 4. Application Integration

### Setting Tenant Context (per transaction)

The application must set tenant context **within an active transaction**:

```sql
-- In application code (using parameterized query):
SET LOCAL app.tenant_id = 'uuid-of-tenant';

-- Or via SQLAlchemy:
await session.execute(text("SET LOCAL app.tenant_id = :tid"), {"tid": str(tenant_id)})
```

### Critical Requirements

1. **Must use `SET LOCAL`** (not `SET`) - transaction-local, not session-local
2. **Must be inside a transaction** - `SET LOCAL` fails outside transaction
3. **Must use parameter binding** - prevents SQL injection
4. **Context auto-cleared on commit/rollback** - `SET LOCAL` scope is transaction

### Example Application Flow

```python
async def get_current_user(db: AsyncSession, token: str):
    # 1. Decode JWT, get user_id and tenant_id
    payload = decode_token(token)
    user_id = UUID(payload["sub"])
    tenant_id = UUID(payload["tenant_id"])
    
    # 2. Resolve live identity (checks membership, status, clearance)
    identity = await resolve_identity(db, user_id, tenant_id)
    if not identity:
        raise HTTPException(401, "Identity not found or inactive")
    
    # 3. Ensure transaction started
    if not db.in_transaction():
        await db.begin()
    
    # 4. Set tenant context for RLS
    await set_tenant_context(db, identity.tenant_id)
    
    # 5. Return identity for API use
    return identity_dict
```

---

## 5. Migration Commands

### Apply Migrations (Production)
```bash
# Run as rag_migrate user
export DATABASE_URL="postgresql+asyncpg://rag_migrate:password@host:5432/multi_tenant_rag"
cd backend
python -m alembic upgrade head
```

### Verify Migration
```bash
# Check current revision
python -m alembic current

# Check RLS enabled
psql -U rag_app -d multi_tenant_rag -c "
SELECT schemaname, tablename, rowsecurity 
FROM pg_tables 
WHERE schemaname='public' 
AND tablename IN ('documents', 'folders', 'groups', 'chunks', 'tenant_members');
"
```

### Rollback (if needed)
```bash
# WARNING: Downgrade removes RLS policies
python -m alembic downgrade -1
```

---

## 6. Connection Pool Configuration

### Production (AsyncPG)
```python
engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)
```

### Critical Settings
- `pool_pre_ping=True` - validates connections before use
- `pool_size=5` - base pool size
- `max_overflow=10` - additional connections under load
- **NO `pool_recycle`** - `SET LOCAL` is transaction-scoped, no stale context

### Context Cleanup Verification
```python
async def get_db() -> AsyncIterator[AsyncSession]:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            # Clear tenant context even if commit/rollback fails
            try:
                await clear_tenant_context(session)
            except Exception:
                pass
```

---

## 7. Testing RLS in Production-Like Environment

### Create Test User (Non-Owner)
```sql
-- Run as superuser
CREATE ROLE rag_test WITH LOGIN PASSWORD 'test_password';
GRANT USAGE ON SCHEMA public TO rag_test;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO rag_test;
GRANT USAGE ON SCHEMA app TO rag_test;
GRANT EXECUTE ON FUNCTION app.current_tenant_id() TO rag_test;
GRANT EXECUTE ON FUNCTION app.has_tenant_context() TO rag_test;
-- IMPORTANT: Do NOT grant table ownership or BYPASSRLS
```

### Test Commands
```bash
# Run as rag_test user
export DATABASE_URL="postgresql+asyncpg://rag_test:test_password@host:5432/multi_tenant_rag"
python -m pytest tests/test_tenant_rls.py -v
```

### Expected Results (as rag_test)
- `test_with_context_sees_own_data` → PASS
- `test_without_context_sees_nothing` → PASS  
- `test_cross_tenant_query_returns_nothing` → PASS
- `test_insert_wrong_tenant_fails` → PASS
- `test_update_cannot_change_tenant` → PASS
- All cross-table isolation tests → PASS

---

## 8. Monitoring and Auditing

### Check RLS Status
```sql
SELECT 
    schemaname,
    tablename,
    rowsecurity,
    (SELECT count(*) FROM pg_policies WHERE tablename = t.tablename) as policy_count
FROM pg_tables t
WHERE schemaname = 'public'
AND tablename IN ('tenants', 'tenant_members', 'groups', 'group_members',
                  'folders', 'documents', 'document_acl', 'chunks',
                  'invites', 'ingestion_jobs', 'audit_log', 'refresh_tokens')
ORDER BY tablename;
```

### Verify FORCE ROW LEVEL SECURITY
```sql
SELECT schemaname, tablename, forcerowsecurity
FROM pg_tables
WHERE schemaname = 'public'
AND tablename IN ('documents', 'folders', 'groups', 'chunks');
```

### Audit Log Queries
```sql
-- Recent tenant context changes (if logged)
SELECT * FROM audit_log 
WHERE event_type IN ('tenant_context_set', 'tenant_context_cleared')
ORDER BY created_at DESC LIMIT 20;
```

---

## 9. Troubleshooting

### Common Issues

| Issue | Cause | Fix |
|-------|-------|-----|
| `SET LOCAL` fails: "cannot run inside a function" | Called outside transaction | Ensure in transaction: `await db.begin()` |
| RLS not blocking cross-tenant queries | User owns tables | Use non-owner role (`rag_app`, not `rag_migrate`) |
| `MissingGreenlet` in tests | Fixture outside async context | Use `@pytest_asyncio.fixture` and proper session management |
| Downgrade fails: table doesn't exist | Tables dropped by test fixtures | Run downgrade on persistent DB |
| Context leaks between requests | `SET` instead of `SET LOCAL` | Use `SET LOCAL` (transaction-scoped) |

### Debug Commands
```sql
-- Check current tenant context
SELECT current_setting('app.tenant_id', true);

-- Check if context is set
SELECT current_setting('app.tenant_id', true) IS NOT NULL 
   AND current_setting('app.tenant_id', true) <> '' AS has_context;

-- View active policies
SELECT * FROM pg_policies WHERE tablename = 'documents';

-- Check table owner
SELECT schemaname, tablename, tableowner 
FROM pg_tables WHERE tablename = 'documents';
```

---

## 10. Production Deployment Checklist

- [ ] Create `rag_migrate` role (migration owner)
- [ ] Create `rag_app` role (runtime, no table ownership)
- [ ] Run migrations as `rag_migrate`
- [ ] Verify all tables owned by `rag_migrate`
- [ ] Verify `rag_app` has SELECT/INSERT/UPDATE/DELETE but not ownership
- [ ] Verify `FORCE ROW LEVEL SECURITY` on all tenant tables
- [ ] Verify `app.current_tenant_id()` function exists and executable by `rag_app`
- [ ] Test RLS with `rag_test` non-owner user
- [ ] Configure connection pool with `pool_pre_ping=True`
- [ ] Verify application sets `SET LOCAL app.tenant_id` per request
- [ ] Verify context cleared on commit/rollback/exception
- [ ] Load test with concurrent multi-tenant requests
- [ ] Audit log captures tenant context events
- [ ] Document rollback procedure

---

## 11. References

- [PostgreSQL Row Level Security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
- [SET LOCAL documentation](https://www.postgresql.org/docs/current/sql-set.html)
- [SQLAlchemy Async Session](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html)
- [Alembic Migration](https://alembic.sqlalchemy.org/en/latest/)
- Project: `docs/PHASE_B4_SECURITY_VERIFICATION.md` for verification results