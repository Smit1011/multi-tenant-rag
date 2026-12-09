from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum as PyEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
)
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


if TYPE_CHECKING:
    from app.models.document import Document


class SensitivityLevel(int, PyEnum):
    public = 0
    internal = 1
    confidential = 2
    restricted = 3


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(nullable=False)
    page: Mapped[int | None] = mapped_column(nullable=True)
    section: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(2560), nullable=True, comment="Qwen3-Embedding-4B, 2560 dimensions (NULL for parent/pending)"
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chunks.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    is_parent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tsv: Mapped[str | None] = mapped_column(TSVECTOR, nullable=True)
    allowed_roles: Mapped[list[str]] = mapped_column(ARRAY(String(50)), nullable=False, default=list)
    allowed_groups: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, default=list
    )
    allowed_users: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, default=list
    )
    denied_users: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, default=list
    )
    sensitivity: Mapped[int] = mapped_column(
        nullable=False, default=SensitivityLevel.public.value
    )
    acl_version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    document: Mapped[Document] = relationship("Document", back_populates="chunks")

    __table_args__ = (
        Index("ix_chunks_tenant_document", "tenant_id", "document_id"),
        Index("ix_chunks_tenant_chunk_index", "tenant_id", "document_id", "chunk_index"),
        # Vector index (ivfflat) skipped: pgvector limit is 2000 dims, we use 2560.
        # Create manually via migration if using HNSW or after dimension reduction.
        Index(
            "ix_chunks_allowed_roles_gin",
            "allowed_roles",
            postgresql_using="gin",
        ),
        Index(
            "ix_chunks_allowed_groups_gin",
            "allowed_groups",
            postgresql_using="gin",
        ),
        Index(
            "ix_chunks_allowed_users_gin",
            "allowed_users",
            postgresql_using="gin",
        ),
        Index(
            "ix_chunks_denied_users_gin",
            "denied_users",
            postgresql_using="gin",
        ),
        Index(
            "ix_chunks_tsv_gin",
            "tsv",
            postgresql_using="gin",
        ),
        CheckConstraint("sensitivity >= 0 AND sensitivity <= 3", name="ck_chunks_sensitivity_range"),
        CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index_nonneg"),
        CheckConstraint("acl_version > 0", name="ck_chunks_acl_version_positive"),
    )


class EmbeddingMeta(Base):
    __tablename__ = "embedding_meta"

    model: Mapped[str] = mapped_column(String(100), primary_key=True)
    dimension: Mapped[int] = mapped_column(nullable=False)
    metric: Mapped[str] = mapped_column(String(50), nullable=False, default="cosine")
    precision: Mapped[str] = mapped_column(String(50), nullable=False, default="float32")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint("dimension > 0", name="ck_embedding_meta_dimension_positive"),
    )