"""add is_superadmin to users and invite_type to invites

Revision ID: f10c0278ff98
Revises: 6621416a80c0
Create Date: 2026-11-05 16:18:07.376691

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "f10c0278ff98"
down_revision: Union[str, Sequence[str], None] = "6621416a80c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add is_superadmin to users
    op.add_column(
        "users",
        sa.Column("is_superadmin", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_users_is_superadmin", "users", ["is_superadmin"])

    # Create invite_type enum
    op.execute("CREATE TYPE invite_type AS ENUM ('member', 'tenant_admin')")

    # Add invite_type, tenant_name, tenant_slug to invites
    op.add_column(
        "invites",
        sa.Column(
            "invite_type",
            sa.Enum("member", "tenant_admin", name="invite_type", create_constraint=False),
            nullable=False,
            server_default="member",
        ),
    )
    op.add_column(
        "invites",
        sa.Column("tenant_name", sa.String(255), nullable=True),
    )
    op.add_column(
        "invites",
        sa.Column("tenant_slug", sa.String(100), nullable=True),
    )
    op.create_index("ix_invites_type_tenant", "invites", ["invite_type", "tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_invites_type_tenant", table_name="invites")
    op.drop_column("invites", "tenant_slug")
    op.drop_column("invites", "tenant_name")
    op.drop_column("invites", "invite_type")
    op.execute("DROP TYPE IF EXISTS invite_type")
    op.drop_index("ix_users_is_superadmin", table_name="users")
    op.drop_column("users", "is_superadmin")