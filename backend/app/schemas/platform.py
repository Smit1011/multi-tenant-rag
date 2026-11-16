from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class PlatformTenantCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    slug: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")


class PlatformTenantResponse(BaseModel):
    id: UUID
    name: str
    slug: str
    status: str
    created_at: datetime
    user_count: int = 0
    document_count: int = 0


class PlatformTenantListResponse(BaseModel):
    tenants: list[PlatformTenantResponse]
    total: int


class PlatformStatsResponse(BaseModel):
    total_tenants: int
    active_tenants: int
    total_users: int
    total_documents: int
    total_chunks: int
    total_storage_bytes: int
    api_requests_24h: int
    avg_query_latency_ms: float