from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, EmailStr, Field


class InviteCreateRequest(BaseModel):
    email: Optional[EmailStr] = None
    role: str = Field(default="member", pattern=r"^(owner|admin|member)$")
    group_id: Optional[str] = None
    max_uses: int = Field(default=1, ge=1, le=100)
    expires_in_hours: int = Field(default=72, ge=1, le=8760)


class InvitePreviewResponse(BaseModel):
    tenant_id: str
    tenant_name: str
    tenant_slug: str
    role: str
    email: Optional[str] = None
    group_name: Optional[str] = None
    expires_at: datetime
    max_uses: int
    used_count: int


class InviteAcceptRequest(BaseModel):
    token: str
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=255)
    email: Optional[EmailStr] = None


class InviteResponse(BaseModel):
    id: str
    tenant_id: str
    email: Optional[str] = None
    role: str
    group_id: Optional[str] = None
    max_uses: int
    used_count: int
    expires_at: datetime
    revoked_at: Optional[datetime] = None
    status: str
    created_at: datetime
    email_status: str = "pending"
    email_sent_at: Optional[datetime] = None


class InviteListResponse(BaseModel):
    invites: list[InviteResponse]
    total: int


class InviteRevokeRequest(BaseModel):
    pass