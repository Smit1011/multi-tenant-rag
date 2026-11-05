"""make tenant_id nullable for tenant_admin invites

Revision ID: d93dc628f2fd
Revises: f10c0278ff98
Create Date: 2026-11-05 16:28:00.710288

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "d93dc628f2fd"
down_revision: Union[str, Sequence[str], None] = "f10c0278ff98"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Make tenant_id nullable for tenant_admin invites
    op.alter_column("invites", "tenant_id", nullable=True)


def downgrade() -> None:
    # Revert: make tenant_id non-nullable (will fail if any tenant_admin invites have NULL tenant_id)
    op.execute("UPDATE invites SET tenant_id = gen_random_uuid() WHERE tenant_id IS NULL")
    op.alter_column("invites", "tenant_id", nullable=False)