from __future__ import annotations

from datetime import datetime
from typing import Annotated, Optional

from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    tenant_slug: Optional[str] = None


class RegisterTenantRequest(BaseModel):
    email: EmailStr
    password: str = Field(
        min_length=8,
        max_length=128,
    )
    full_name: str = Field(min_length=1, max_length=255)
    tenant_name: str = Field(min_length=1, max_length=255)
    tenant_slug: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")


class SwitchTenantRequest(BaseModel):
    tenant_slug: str
    refresh_token: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: Optional[str] = None
    all_devices: bool = False



class InviteCreateRequest(BaseModel):
    email: Optional[EmailStr] = None
    role: str = Field(default="member", pattern=r"^(owner|admin|member)$")
    group_id: Optional[str] = None
    max_uses: int = Field(default=1, ge=1, le=100)
    expires_in_hours: int = Field(default=72, ge=1, le=8760)


class InviteAcceptRequest(BaseModel):
    token: str
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=255)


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


class InviteListResponse(BaseModel):
    invites: list[InviteResponse]
    total: int


class MeResponse(BaseModel):
    user_id: str
    email: str
    full_name: Optional[str] = None
    is_active: bool
    tenant_id: Optional[str] = None
    tenant_name: Optional[str] = None
    tenant_slug: Optional[str] = None
    role: Optional[str] = None
    clearance: Optional[int] = None
    groups: list[str] = []
    memberships: list["TenantMembershipResponse"] = []


class TenantMembershipResponse(BaseModel):
    tenant_id: str
    tenant_name: str
    tenant_slug: str
    role: str
    clearance: int
    status: str
    joined_at: datetime


MeResponse.model_rebuild()


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirmRequest(BaseModel):
    token: str
    password: str = Field(min_length=8, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=128)


class SessionTicketRequest(BaseModel):
    refresh_token: str


class SessionTicketResponse(BaseModel):
    ticket: str


class SessionCookieRequest(BaseModel):
    ticket: str