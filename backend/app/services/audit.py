from __future__ import annotations

import asyncio
import hashlib
import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import AuditLog


async def log_audit_event(
    db: AsyncSession,
    tenant_id: UUID,
    user_id: UUID | None,
    event_type: str,
    request_id: UUID,
    ip: str | None,
    metadata: dict,
) -> None:
    """Write audit log entry with hash chain."""
    # Get previous hash for this tenant
    stmt = select(AuditLog.entry_hash).where(
        AuditLog.tenant_id == tenant_id
    ).order_by(AuditLog.created_at.desc()).limit(1)
    result = await db.execute(stmt)
    prev_hash = result.scalar_one_or_none()

    # Compute entry hash
    data = f"{tenant_id}{user_id or ''}{event_type}{request_id}{ip or ''}{json.dumps(metadata, sort_keys=True, default=str)}{prev_hash or ''}"
    entry_hash = hashlib.sha256(data.encode()).hexdigest()

    audit = AuditLog(
        tenant_id=tenant_id,
        user_id=user_id,
        event_type=event_type,
        request_id=request_id,
        ip=ip,
        metadata=metadata,
        prev_hash=prev_hash,
        entry_hash=entry_hash,
    )
    db.add(audit)
    await db.flush()


async def _log_audit_background(
    db: AsyncSession,
    tenant_id: UUID,
    user_id: UUID | None,
    event_type: str,
    request_id: UUID,
    ip: str | None,
    metadata: dict,
) -> None:
    """Background task for audit logging."""
    try:
        await log_audit_event(db, tenant_id, user_id, event_type, request_id, ip, metadata)
    except Exception:
        # Log error but don't raise - audit logging should not break the main flow
        pass


def audit_log(
    db: AsyncSession,
    tenant_id: UUID,
    user_id: UUID | None,
    event_type: str,
    request_id: UUID,
    ip: str | None,
    metadata: dict,
) -> None:
    """Fire-and-forget audit logging (async background task)."""
    asyncio.create_task(_log_audit_background(db, tenant_id, user_id, event_type, request_id, ip, metadata))