"""fix_platform_context_security

Revision ID: 2003f85dee3f
Revises: 8668cd5e3b77
Create Date: 2026-11-16 16:34:46.644413

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '2003f85dee3f'
down_revision: Union[str, Sequence[str], None] = '8668cd5e3b77'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # =========================================================================
    # Fix platform context security: replace freely settable config parameter
    # with role-based check. Only connections authenticated as 'rag_platform'
    # role (with BYPASSRLS) can access NULL-tenant invites.
    # =========================================================================

    # Drop the policies that depend on the function first
    op.execute("DROP POLICY IF EXISTS invites_select_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_insert_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_update_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_delete_policy ON invites")

    # Drop the freely settable platform_context function
    op.execute("DROP FUNCTION IF EXISTS app.has_platform_context()")

    # Create new function that checks if current PostgreSQL user is platform role
    # This requires the DBA to create a 'rag_platform' role with BYPASSRLS
    # for platform operations. Ordinary 'rag_app' role cannot bypass RLS.
    op.execute("""
        CREATE OR REPLACE FUNCTION app.has_platform_context()
        RETURNS boolean AS $$
        SELECT current_user = 'rag_platform' OR session_user = 'rag_platform'
        $$ LANGUAGE sql STABLE PARALLEL SAFE;
    """)
    op.execute("GRANT EXECUTE ON FUNCTION app.has_platform_context() TO PUBLIC")

    # =========================================================================
    # Recreate invites policies with the secure platform context check
    # =========================================================================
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


def downgrade() -> None:
    # Restore the freely settable platform_context function
    op.execute("DROP POLICY IF EXISTS invites_select_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_insert_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_update_policy ON invites")
    op.execute("DROP POLICY IF EXISTS invites_delete_policy ON invites")

    op.execute("DROP FUNCTION IF EXISTS app.has_platform_context()")

    op.execute("""
        CREATE OR REPLACE FUNCTION app.has_platform_context()
        RETURNS boolean AS $$
        SELECT current_setting('app.platform_context', true) = 'true'
        $$ LANGUAGE sql STABLE PARALLEL SAFE;
    """)
    op.execute("GRANT EXECUTE ON FUNCTION app.has_platform_context() TO PUBLIC")

    # Restore invites policies with NULL tenant_id access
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