from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class FolderCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_id: Optional[UUID] = None
    sensitivity: int = Field(default=0, ge=0, le=3)


class FolderUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    parent_id: Optional[UUID] = None
    sensitivity: Optional[int] = Field(None, ge=0, le=3)


class FolderResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    parent_id: Optional[UUID] = None
    name: str
    path: str
    sensitivity: int
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    deleted_at: Optional[datetime] = None


class FolderListResponse(BaseModel):
    folders: list[FolderResponse]
    total: int