from __future__ import annotations

import hashlib
import json
from uuid import UUID

from sqlalchemy import select, text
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
    """Append a tenant-scoped, hash-chained audit event.

    Must run inside the caller's transaction. The advisory lock serializes
    hash-chain appends for this tenant until that transaction completes.
    """
    from app.services.audit_hashing import calculate_audit_hash

    await db.execute(
        text(
            """
            SELECT pg_advisory_xact_lock(
                hashtextextended(CAST(:tenant_id AS text), 0)
            )
            """
        ),
        {"tenant_id": str(tenant_id)},
    )

    stmt = (
        select(AuditLog.entry_hash)
        .where(AuditLog.tenant_id == tenant_id)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    result = await db.execute(stmt)
    prev_hash = result.scalar_one_or_none()

    payload = {
        "tenant_id": str(tenant_id),
        "user_id": str(user_id) if user_id else None,
        "event_type": event_type,
        "request_id": str(request_id),
        "ip": ip,
        "metadata": metadata,
        "prev_hash": prev_hash,
    }
    canonical_payload = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    )
    entry_hash = calculate_audit_hash(
        tenant_id=tenant_id,
        user_id=user_id,
        event_type=event_type,
        request_id=request_id,
        ip=ip,
        metadata=metadata,
        prev_hash=prev_hash,
    )
    db.add(
        AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            event_type=event_type,
            request_id=request_id,
            ip=ip,
            meta_data=metadata,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
    )
    await db.flush()


async def audit_log(
    db: AsyncSession,
    tenant_id: UUID,
    user_id: UUID | None,
    event_type: str,
    request_id: UUID,
    ip: str | None,
    metadata: dict,
) -> None:
    """Write the audit event in the caller's transaction."""
    await log_audit_event(
        db=db,
        tenant_id=tenant_id,
        user_id=user_id,
        event_type=event_type,
        request_id=request_id,
        ip=ip,
        metadata=metadata,
    )