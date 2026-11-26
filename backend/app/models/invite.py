from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum as PyEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class InviteStatus(str, PyEnum):
    pending = "pending"
    accepted = "accepted"
    revoked = "revoked"
    expired = "expired"


class InviteType(str, PyEnum):
    member = "member"
    tenant_admin = "tenant_admin"


class InviteEmailStatus(str, PyEnum):
    pending = "pending"
    sent = "sent"
    failed = "failed"


class Invite(Base):
    __tablename__ = "invites"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    email: Mapped[str | None] = mapped_column(String(320), nullable=True, index=True)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="member")
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    max_uses: Mapped[int] = mapped_column(nullable=False, default=1)
    used_count: Mapped[int] = mapped_column(nullable=False, default=0)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[InviteStatus] = mapped_column(
        String(20), nullable=False, default=InviteStatus.pending.value
    )
    invite_type: Mapped[InviteType] = mapped_column(
        Enum(InviteType, name="invite_type", create_constraint=False),
        nullable=False,
        default=InviteType.member,
    )
    tenant_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tenant_slug: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    email_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=InviteEmailStatus.pending.value, server_default="pending"
    )
    email_attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    email_last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    email_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_invites_tenant_status_expires", "tenant_id", "status", "expires_at"),
        Index("ix_invites_email_tenant", "email", "tenant_id"),
        Index("ix_invites_type_tenant", "invite_type", "tenant_id"),
        CheckConstraint("max_uses > 0", name="ck_invites_max_uses_positive"),
        CheckConstraint("used_count >= 0 AND used_count <= max_uses", name="ck_invites_used_count_range"),
        CheckConstraint("expires_at > created_at", name="ck_invites_expires_after_created"),
    )