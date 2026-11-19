"""add_rls_policies

Revision ID: f2f38115eb6d
Revises: d93dc628f2fd
Create Date: 2026-11-16 15:32:29.293873

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'f2f38115eb6d'
down_revision: Union[str, Sequence[str], None] = 'd93dc628f2fd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create the app schema if it doesn't exist
    op.execute("CREATE SCHEMA IF NOT EXISTS app")

    # Create the function to get the current tenant ID from transaction-local setting
    op.execute("""
        CREATE OR REPLACE FUNCTION app.current_tenant_id()
        RETURNS uuid AS $$
        SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid
        $$ LANGUAGE sql STABLE PARALLEL SAFE;
    """)

    # Create the function to check if tenant context is set
    op.execute("""
        CREATE OR REPLACE FUNCTION app.has_tenant_context()
        RETURNS boolean AS $$
        SELECT current_setting('app.tenant_id', true) IS NOT NULL
           AND current_setting('app.tenant_id', true) <> ''
        $$ LANGUAGE sql STABLE PARALLEL SAFE;
    """)

    # Grant usage on app schema to public (so the functions can be called)
    op.execute("GRANT USAGE ON SCHEMA app TO PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION app.current_tenant_id() TO PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION app.has_tenant_context() TO PUBLIC")

    # =========================================================================
    # TENANTS table - uses id instead of tenant_id
    # =========================================================================
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY tenants_select_policy ON tenants
        FOR SELECT
        USING (
            id = app.current_tenant_id()
            OR app.current_tenant_id() IS NULL
        )
    """)

    op.execute("""
        CREATE POLICY tenants_insert_policy ON tenants
        FOR INSERT
        WITH CHECK (
            id = app.current_tenant_id()
            OR app.current_tenant_id() IS NULL
        )
    """)

    op.execute("""
        CREATE POLICY tenants_update_policy ON tenants
        FOR UPDATE
        USING (
            id = app.current_tenant_id()
            OR app.current_tenant_id() IS NULL
        )
        WITH CHECK (
            id = app.current_tenant_id()
            OR app.current_tenant_id() IS NULL
        )
    """)

    op.execute("""
        CREATE POLICY tenants_delete_policy ON tenants
        FOR DELETE
        USING (
            id = app.current_tenant_id()
            OR app.current_tenant_id() IS NULL
        )
    """)

    # =========================================================================
    # TENANT_MEMBERS table
    # =========================================================================
    op.execute("ALTER TABLE tenant_members ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_members FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY tenant_members_select_policy ON tenant_members
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY tenant_members_insert_policy ON tenant_members
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY tenant_members_update_policy ON tenant_members
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY tenant_members_delete_policy ON tenant_members
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # GROUPS table
    # =========================================================================
    op.execute("ALTER TABLE groups ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE groups FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY groups_select_policy ON groups
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY groups_insert_policy ON groups
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY groups_update_policy ON groups
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY groups_delete_policy ON groups
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # GROUP_MEMBERS table
    # =========================================================================
    op.execute("ALTER TABLE group_members ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE group_members FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY group_members_select_policy ON group_members
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY group_members_insert_policy ON group_members
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY group_members_update_policy ON group_members
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY group_members_delete_policy ON group_members
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # FOLDERS table
    # =========================================================================
    op.execute("ALTER TABLE folders ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE folders FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY folders_select_policy ON folders
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY folders_insert_policy ON folders
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY folders_update_policy ON folders
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY folders_delete_policy ON folders
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # DOCUMENTS table
    # =========================================================================
    op.execute("ALTER TABLE documents ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE documents FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY documents_select_policy ON documents
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY documents_insert_policy ON documents
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY documents_update_policy ON documents
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY documents_delete_policy ON documents
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # DOCUMENT_ACL table
    # =========================================================================
    op.execute("ALTER TABLE document_acl ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE document_acl FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY document_acl_select_policy ON document_acl
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY document_acl_insert_policy ON document_acl
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY document_acl_update_policy ON document_acl
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY document_acl_delete_policy ON document_acl
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # CHUNKS table
    # =========================================================================
    op.execute("ALTER TABLE chunks ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE chunks FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY chunks_select_policy ON chunks
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY chunks_insert_policy ON chunks
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY chunks_update_policy ON chunks
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY chunks_delete_policy ON chunks
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # INVITES table (tenant_id is nullable for tenant_admin invites)
    # =========================================================================
    op.execute("ALTER TABLE invites ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE invites FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY invites_select_policy ON invites
        FOR SELECT
        USING (tenant_id = app.current_tenant_id() OR tenant_id IS NULL)
    """)

    op.execute("""
        CREATE POLICY invites_insert_policy ON invites
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id() OR tenant_id IS NULL)
    """)

    op.execute("""
        CREATE POLICY invites_update_policy ON invites
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id() OR tenant_id IS NULL)
        WITH CHECK (tenant_id = app.current_tenant_id() OR tenant_id IS NULL)
    """)

    op.execute("""
        CREATE POLICY invites_delete_policy ON invites
        FOR DELETE
        USING (tenant_id = app.current_tenant_id() OR tenant_id IS NULL)
    """)

    # =========================================================================
    # INGESTION_JOBS table
    # =========================================================================
    op.execute("ALTER TABLE ingestion_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion_jobs FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY ingestion_jobs_select_policy ON ingestion_jobs
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY ingestion_jobs_insert_policy ON ingestion_jobs
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY ingestion_jobs_update_policy ON ingestion_jobs
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY ingestion_jobs_delete_policy ON ingestion_jobs
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # =========================================================================
    # AUDIT_LOG table
    # =========================================================================
    op.execute("ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_log FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY audit_log_select_policy ON audit_log
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY audit_log_insert_policy ON audit_log
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    # Audit log should not be updated or deleted (append-only)
    # No UPDATE/DELETE policies needed

    # =========================================================================
    # REFRESH_TOKENS table
    # =========================================================================
    op.execute("ALTER TABLE refresh_tokens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE refresh_tokens FORCE ROW LEVEL SECURITY")

    op.execute("""
        CREATE POLICY refresh_tokens_select_policy ON refresh_tokens
        FOR SELECT
        USING (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY refresh_tokens_insert_policy ON refresh_tokens
        FOR INSERT
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY refresh_tokens_update_policy ON refresh_tokens
        FOR UPDATE
        USING (tenant_id = app.current_tenant_id())
        WITH CHECK (tenant_id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY refresh_tokens_delete_policy ON refresh_tokens
        FOR DELETE
        USING (tenant_id = app.current_tenant_id())
    """)

    # NOTE: password_reset_tokens table does NOT have tenant_id column
    # It is protected via user_id -> tenant_members relationship
    # No RLS policies applied to password_reset_tokens


def downgrade() -> None:
    # Drop all policies
    tables_with_tenant_id = [
        'refresh_tokens', 'audit_log', 'ingestion_jobs', 'invites',
        'chunks', 'document_acl', 'documents', 'folders',
        'group_members', 'groups', 'tenant_members', 'tenants'
    ]

    for table in tables_with_tenant_id:
        op.execute(f"DROP POLICY IF EXISTS {table}_select_policy ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_insert_policy ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_update_policy ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_delete_policy ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    # Drop functions
    op.execute("DROP FUNCTION IF EXISTS app.has_tenant_context()")
    op.execute("DROP FUNCTION IF EXISTS app.current_tenant_id()")

    # Drop app schema
    # Preserve the app schema; it may contain shared database functions.
    # Drop only the functions created by this migration.