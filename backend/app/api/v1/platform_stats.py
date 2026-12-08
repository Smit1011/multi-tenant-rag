from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_superadmin, get_platform_db
from app.models.tenant import Tenant, TenantMember
from app.models.document import Document
from app.models.chunk import Chunk
from app.models.user import User
from app.schemas.platform import PlatformStatsResponse

router = APIRouter(prefix="/platform", tags=["platform"])


@router.get("/stats", response_model=PlatformStatsResponse)
async def get_platform_stats(
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> PlatformStatsResponse:
    """Get platform-wide statistics (superadmin only)."""
    # Total tenants
    total_tenants_result = await db.execute(
        select(func.count()).select_from(Tenant).where(Tenant.deleted_at.is_(None))
    )
    total_tenants = total_tenants_result.scalar_one()

    # Active tenants
    active_tenants_result = await db.execute(
        select(func.count()).select_from(Tenant).where(
            Tenant.deleted_at.is_(None),
            Tenant.status == "active",
        )
    )
    active_tenants = active_tenants_result.scalar_one()

    # Total users
    total_users_result = await db.execute(
        select(func.count()).select_from(User).where(User.deleted_at.is_(None))
    )
    total_users = total_users_result.scalar_one()

    # Total documents
    total_docs_result = await db.execute(
        select(func.count()).select_from(Document).where(Document.deleted_at.is_(None))
    )
    total_documents = total_docs_result.scalar_one()

    # Total chunks
    total_chunks_result = await db.execute(
        select(func.count()).select_from(Chunk)
    )
    total_chunks = total_chunks_result.scalar_one()

    # Total storage bytes
    total_storage_result = await db.execute(
        select(func.sum(Document.size_bytes)).where(Document.deleted_at.is_(None))
    )
    total_storage = total_storage_result.scalar_one() or 0

    # API requests in last 24h - placeholder (would need metrics table)
    api_requests_24h = 0

    # Average query latency - placeholder
    avg_query_latency_ms = 0.0

    return PlatformStatsResponse(
        total_tenants=total_tenants,
        active_tenants=active_tenants,
        total_users=total_users,
        total_documents=total_documents,
        total_chunks=total_chunks,
        total_storage_bytes=total_storage,
        api_requests_24h=api_requests_24h,
        avg_query_latency_ms=avg_query_latency_ms,
    )