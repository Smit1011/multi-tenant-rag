from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.audit_hashing import calculate_audit_hash
from app.api.deps import get_current_user, get_db
from app.models.audit import AuditLog
from app.schemas.audit import (
    AuditLogListResponse,
    AuditLogResponse,
    AuditVerifyResponse,
    AuditAlertListResponse,
    AuditAlertResponse,
)

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("", response_model=AuditLogListResponse)
async def list_audit_events(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    event_type: Optional[str] = Query(None),
    user_id: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuditLogListResponse:
    """List audit events for the current tenant (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can view audit logs",
        )

    tenant_id = UUID(current_user["tenant_id"])

    stmt = select(AuditLog).where(
        AuditLog.tenant_id == UUID(current_user["tenant_id"]),
    ).order_by(AuditLog.created_at.desc()).offset(skip).limit(limit)

    if event_type:
        stmt = stmt.where(AuditLog.event_type == event_type)
    if user_id:
        stmt = stmt.where(AuditLog.user_id == UUID(user_id))
    if start_date:
        from datetime import datetime
        stmt = stmt.where(AuditLog.created_at >= datetime.fromisoformat(start_date))
    if end_date:
        from datetime import datetime
        stmt = stmt.where(AuditLog.created_at <= datetime.fromisoformat(end_date))

    count_stmt = select(func.count()).select_from(AuditLog).where(
        AuditLog.tenant_id == UUID(current_user["tenant_id"]),
    )
    if event_type:
        count_stmt = count_stmt.where(AuditLog.event_type == event_type)
    if user_id:
        count_stmt = count_stmt.where(AuditLog.user_id == UUID(user_id))
    if start_date:
        count_stmt = count_stmt.where(AuditLog.created_at >= datetime.fromisoformat(start_date))
    if end_date:
        count_stmt = count_stmt.where(AuditLog.created_at <= datetime.fromisoformat(end_date))

    result = await db.execute(stmt)
    events = result.scalars().all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    return AuditLogListResponse(
        events=[
            AuditLogResponse(
                id=e.id,
                tenant_id=e.tenant_id,
                user_id=e.user_id,
                event_type=e.event_type,
                request_id=e.request_id,
                ip=e.ip,
                metadata=e.meta_data,
                prev_hash=e.prev_hash,
                entry_hash=e.entry_hash,
                created_at=e.created_at,
            )
            for e in events
        ],
        total=total,
    )


@router.get("/verify", response_model=AuditVerifyResponse)
async def verify_audit_chain(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuditVerifyResponse:
    """Verify the audit log hash chain integrity (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can verify audit chain",
        )

    tenant_id = UUID(current_user["tenant_id"])

    stmt = select(AuditLog).where(
        AuditLog.tenant_id == tenant_id,
    ).order_by(AuditLog.created_at.asc(),AuditLog.id.asc(),)

    result = await db.execute(stmt)
    events = result.scalars().all()

    if not events:
        return AuditVerifyResponse(
            valid=True,
            verified_count=0,
            details="No events to verify",
        )

    prev_hash = None
    valid = True
    first_invalid = None

    for i, event in enumerate(events):
        # First verify that the previous hash link is correct
        if event.prev_hash != prev_hash:
            valid = False
            first_invalid = event.id
            break

        # Recalculate the event hash using the shared helper
        expected_hash = calculate_audit_hash(
            tenant_id=event.tenant_id,
            user_id=event.user_id,
            event_type=event.event_type,
            request_id=event.request_id,
            ip=event.ip,
            metadata=event.meta_data,
            prev_hash=prev_hash,
        )

        if event.entry_hash != expected_hash:
            valid = False
            first_invalid = event.id
            break

        prev_hash = event.entry_hash

    return AuditVerifyResponse(
        valid=valid,
        verified_count=len(events) if valid else i,
        first_invalid_event_id=first_invalid,
        details="Hash chain verified successfully" if valid else f"Hash chain broken at event {first_invalid}",
    )



@router.get("/alerts", response_model=AuditAlertListResponse)
async def list_audit_alerts(
    skip: int = 0,
    limit: int = 50,
    acknowledged: Optional[bool] = None,
    severity: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuditAlertListResponse:
    """List security alerts (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can view security alerts",
        )

    # This is a placeholder - in a full implementation, alerts would be a separate table
    # For now, return empty list
    return AuditAlertListResponse(
        alerts=[],
        total=0,
    )


@router.get("/{event_id}", response_model=AuditLogResponse)
async def get_audit_event(
    event_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuditLogResponse:
    """Get a specific audit event (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can view audit logs",
        )

    tenant_id = UUID(current_user["tenant_id"])
    event = await db.get(AuditLog, event_id)

    if not event or event.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audit event not found",
        )

    return AuditLogResponse(
        id=event.id,
        tenant_id=event.tenant_id,
        user_id=event.user_id,
        event_type=event.event_type,
        request_id=event.request_id,
        ip=event.ip,
        metadata=event.meta_data,
        prev_hash=event.prev_hash,
        entry_hash=event.entry_hash,
        created_at=event.created_at,
    )



