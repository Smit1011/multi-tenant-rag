"""Add invite email delivery tracking columns

Revision ID: b5a1c2d3e4f5
Revises: 2003f85dee3f
Create Date: 2026-11-26 10:45:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b5a1c2d3e4f5"
down_revision: Union[str, Sequence[str], None] = "2003f85dee3f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "invites",
        sa.Column("email_status", sa.String(length=20), nullable=False, server_default="pending"),
    )
    op.add_column(
        "invites",
        sa.Column("email_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "invites",
        sa.Column("email_last_error", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "invites",
        sa.Column("email_sent_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("invites", "email_sent_at")
    op.drop_column("invites", "email_last_error")
    op.drop_column("invites", "email_attempts")
    op.drop_column("invites", "email_status")
