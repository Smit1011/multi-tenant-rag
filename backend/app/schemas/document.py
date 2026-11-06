from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class DocumentCreateRequest(BaseModel):
    folder_id: Optional[UUID] = None


class DocumentResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    folder_id: Optional[UUID] = None
    title: str
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    sensitivity: int
    owner_id: UUID
    status: str
    acl_version: int
    created_at: datetime
    updated_at: datetime


class DocumentListResponse(BaseModel):
    documents: list[DocumentResponse]
    total: int


class DocumentStatusResponse(BaseModel):
    document_id: UUID
    title: str
    filename: str
    status: str
    job_status: Optional[str] = None
    job_error: Optional[str] = None
    chunks_count: int = 0
    created_at: datetime
    updated_at: datetime


class DocumentUpdateRequest(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=500)
    folder_id: Optional[UUID] = None
    sensitivity: Optional[int] = Field(None, ge=0, le=3)


class DocumentReprocessRequest(BaseModel):
    pass