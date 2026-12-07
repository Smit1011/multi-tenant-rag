from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class TenantMemberUpdateRequest(BaseModel):
    role: Optional[str] = Field(None, pattern=r"^(owner|admin|member)$")
    clearance: Optional[int] = Field(None, ge=0, le=3)
    status: Optional[str] = Field(None, pattern=r"^(active|inactive|pending)$")


class TenantMemberResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    user_id: UUID
    email: Optional[str] = None
    full_name: Optional[str] = None
    department: Optional[str] = None
    role: str
    clearance: int
    status: str
    joined_at: datetime
    deleted_at: Optional[datetime] = None


class TenantMemberListResponse(BaseModel):
    members: list[TenantMemberResponse]
    total: int