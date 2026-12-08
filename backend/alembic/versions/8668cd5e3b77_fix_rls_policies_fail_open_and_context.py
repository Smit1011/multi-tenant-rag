"""fix_rls_policies_fail_open_and_context

Revision ID: 8668cd5e3b77
Revises: f2f38115eb6d
Create Date: 2026-11-16 16:09:37.672267

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '8668cd5e3b77'
down_revision: Union[str, Sequence[str], None] = 'f2f38115eb6d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # =========================================================================
    # Add platform context function for platform/superadmin operations
    # Must be created BEFORE policies that reference it
    # =========================================================================
    op.execute("""
        CREATE OR REPLACE FUNCTION app.has_platform_context()
        RETURNS boolean AS $$
        SELECT current_setting('app.platform_context', true) = 'true'
        $$ LANGUAGE sql STABLE PARALLEL SAFE;
    """)
    op.execute("GRANT EXECUTE ON FUNCTION app.has_platform_context() TO PUBLIC")

    # =========================================================================
    # Fix TENANTS table - remove fail-open behavior (IS NULL bypass)
    # =========================================================================
    # Drop existing policies
    op.execute("DROP POLICY IF EXISTS tenants_select_policy ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_insert_policy ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_update_policy ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_delete_policy ON tenants")

    # Recreate with strict tenant isolation - NO fail-open
    # Platform operations should use a separate mechanism (BYPASSRLS role), not NULL context
    op.execute("""
        CREATE POLICY tenants_select_policy ON tenants
        FOR SELECT
        USING (id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY tenants_insert_policy ON tenants
        FOR INSERT
        WITH CHECK (id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY tenants_update_policy ON tenants
        FOR UPDATE
        USING (id = app.current_tenant_id())
        WITH CHECK (id = app.current_tenant_id())
    """)

    op.execute("""
        CREATE POLICY tenants_delete_policy ON tenants
        FOR DELETE
        USING (id = app.current_tenant_id())
    """)

    # =========================================================================
    # Fix INVITES table - tenant_admin invites have NULL tenant_id
    # These should only be accessible by platform/superadmin operations
    # which use a separate BYPASSRLS role, not by ordinary tenant users
    # =========================================================================
    op.execute("DROP POLICY IF EXISTS invites_select_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_insert_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_update_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_delete_policy ON invites")

    # Ordinary tenant users can only access invites for their own tenant
    # tenant_admin invites (NULL tenant_id) are only visible to platform role
    op.execute("""
        CREATE POLICY invites_select_policy ON invites
        FOR SELECT
        USING (
            tenant_id = app.current_tenant_id()
            OR (tenant_id IS NULL AND app.has_platform_context())
        )
    """)

    op.execute("""
        CREATE POLICY invites_insert_policy ON invites
        FOR INSERT
        WITH CHECK (
            tenant_id = app.current_tenant_id()
            OR (tenant_id IS NULL AND app.has_platform_context())
        )
    """)

    op.execute("""
        CREATE POLICY invites_update_policy ON invites
        FOR UPDATE
        USING (
            tenant_id = app.current_tenant_id()
            OR (tenant_id IS NULL AND app.has_platform_context())
        )
        WITH CHECK (
            tenant_id = app.current_tenant_id()
            OR (tenant_id IS NULL AND app.has_platform_context())
        )
    """)

    op.execute("""
        CREATE POLICY invites_delete_policy ON invites
        FOR DELETE
        USING (
            tenant_id = app.current_tenant_id()
            OR (tenant_id IS NULL AND app.has_platform_context())
        )
    """)

    # =========================================================================
    # Ensure all tables have FORCE ROW LEVEL SECURITY
    # =========================================================================
    # (Should already be set, but ensure it)
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_members FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE groups FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE group_members FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE folders FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE documents FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE document_acl FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE chunks FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE invites FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion_jobs FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_log FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE refresh_tokens FORCE ROW LEVEL SECURITY")

    # =========================================================================
    # Add policy to prevent UPDATE on audit_log (append-only enforcement)
    # =========================================================================
    op.execute("DROP POLICY IF EXISTS audit_log_update_policy ON audit_log")
    op.execute("DROP POLICY IF EXISTS audit_log_delete_policy ON audit_log")
    # No UPDATE/DELETE policies for audit_log - append only


def downgrade() -> None:
    # Restore original policies with fail-open for tenants
    op.execute("DROP POLICY IF EXISTS tenants_select_policy ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_insert_policy ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_update_policy ON tenants")
    op.execute("DROP POLICY IF EXISTS tenants_delete_policy ON tenants")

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

    # Restore invites policies with NULL tenant_id access
    op.execute("DROP POLICY IF EXISTS invites_select_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_insert_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_update_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_delete_policy ON invites")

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

    # Drop platform context function
    op.execute("DROP FUNCTION IF EXISTS app.has_platform_context()")

    # Remove FORCE ROW LEVEL SECURITY
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_members NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE groups NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE group_members NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE folders NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE documents NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE document_acl NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE chunks NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE invites NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion_jobs NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_log NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE refresh_tokens NO FORCE ROW LEVEL SECURITY")