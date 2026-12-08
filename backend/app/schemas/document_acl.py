from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class DocumentACLCreateRequest(BaseModel):
    principal_type: str = Field(pattern=r"^(user|role|group)$")
    principal_id: UUID
    permission: str = Field(default="allow", pattern=r"^(allow|deny)$")


class DocumentACLUpdateRequest(BaseModel):
    permission: Optional[str] = Field(None, pattern=r"^(allow|deny)$")


class DocumentACLResponse(BaseModel):
    id: UUID
    document_id: UUID
    tenant_id: UUID
    principal_type: str
    principal_id: UUID
    permission: str
    created_at: datetime


class DocumentACLListResponse(BaseModel):
    acl_entries: list[DocumentACLResponse]
    total: int