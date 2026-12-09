"""Add parent-child chunk columns, tsvector GIN index, and document batch_id

Revision ID: c6d7e8f9a0b1
Revises: b5a1c2d3e4f5
Create Date: 2026-12-09 14:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "c6d7e8f9a0b1"
down_revision: Union[str, Sequence[str], None] = "b5a1c2d3e4f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("chunks", "embedding", nullable=True)
    op.add_column(
        "chunks",
        sa.Column(
            "parent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chunks.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "chunks",
        sa.Column("is_parent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "chunks",
        sa.Column("tsv", postgresql.TSVECTOR(), nullable=True),
    )
    op.create_index("ix_chunks_parent_id", "chunks", ["parent_id"])
    op.create_index("ix_chunks_tsv_gin", "chunks", ["tsv"], postgresql_using="gin")

    op.add_column(
        "documents",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index("ix_documents_batch_id", "documents", ["batch_id"])


def downgrade() -> None:
    op.drop_index("ix_documents_batch_id", table_name="documents")
    op.drop_column("documents", "batch_id")

    op.drop_index("ix_chunks_tsv_gin", table_name="chunks")
    op.drop_index("ix_chunks_parent_id", table_name="chunks")
    op.drop_column("chunks", "tsv")
    op.drop_column("chunks", "is_parent")
    op.drop_column("chunks", "parent_id")
    op.alter_column("chunks", "embedding", nullable=False)
