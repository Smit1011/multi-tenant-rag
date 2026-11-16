from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class AuditLogResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    user_id: Optional[UUID] = None
    event_type: str
    request_id: UUID
    ip: Optional[str] = None
    metadata: dict
    prev_hash: Optional[str] = None
    entry_hash: str
    created_at: datetime


class AuditLogListResponse(BaseModel):
    events: list[AuditLogResponse]
    total: int


class AuditVerifyResponse(BaseModel):
    valid: bool
    verified_count: int
    first_invalid_event_id: Optional[UUID] = None
    details: Optional[str] = None


class AuditAlertResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    alert_type: str
    severity: str
    message: str
    metadata: dict
    acknowledged: bool
    acknowledged_at: Optional[datetime] = None
    acknowledged_by: Optional[UUID] = None
    created_at: datetime


class AuditAlertListResponse(BaseModel):
    alerts: list[AuditAlertResponse]
    total: int