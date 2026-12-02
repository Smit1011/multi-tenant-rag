from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_superadmin, get_platform_db
from app.core.config import get_settings
from app.core.security import generate_token_hash, hash_token
from app.models.invite import Invite, InviteEmailStatus, InviteStatus, InviteType
from app.models.tenant import Tenant, TenantMember
from app.models.document import Document
from app.models.user import User
from app.repositories.user import InviteRepository, TenantRepository, UserRepository
from app.services.email import dispatch_invite_email_task

router = APIRouter(prefix="/platform", tags=["platform"])
settings = get_settings()


class TenantAdminInviteRequest(BaseModel):
    email: EmailStr
    tenant_name: str = Field(min_length=1, max_length=255)
    tenant_slug: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")
    expires_in_hours: int = Field(default=168, ge=1, le=8760)


class TenantAdminInviteResponse(BaseModel):
    invite_id: str
    invite_url: str
    expires_at: datetime


class TenantListResponse(BaseModel):
    tenants: list["TenantResponse"]
    total: int


class TenantUpdateRequest(BaseModel):
    status: str = Field(pattern=r"^(active|suspended|deleted)$")


class TenantResponse(BaseModel):
    id: str
    name: str
    slug: str
    status: str
    created_at: datetime
    user_count: int = 0
    document_count: int = 0


TenantListResponse.model_rebuild()


@router.post("/tenant-admins/invite", response_model=TenantAdminInviteResponse, status_code=status.HTTP_201_CREATED)
async def invite_tenant_admin(
    request: TenantAdminInviteRequest,
    background_tasks: BackgroundTasks,
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> TenantAdminInviteResponse:
    """Invite a tenant admin to create a new tenant."""
    tenant_repo = TenantRepository(db)
    invite_repo = InviteRepository(db)

    # Check if tenant slug already exists
    existing = await tenant_repo.get_by_slug(request.tenant_slug)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tenant slug already taken",
        )

    # Check if there's already a pending tenant_admin invite with the same slug
    existing_invite = await invite_repo.get_by_tenant_slug(request.tenant_slug)
    if existing_invite:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tenant slug already has a pending invitation",
        )

    # Generate invite token
    raw_token = generate_token_hash()
    token_hash = hash_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=request.expires_in_hours)

    # Create invite with type tenant_admin (tenant_id is NULL until accepted)
    invite = Invite(
        tenant_id=None,
        token_hash=token_hash,
        expires_at=expires_at,
        created_by=UUID(current_superadmin["sub"]),
        email=request.email,
        role="owner",
        invite_type=InviteType.tenant_admin,
        tenant_name=request.tenant_name,
        tenant_slug=request.tenant_slug,
        max_uses=1,
        email_status=InviteEmailStatus.pending.value,
    )
    db.add(invite)
    await db.flush()

    invite_url = f"{settings.frontend_url.rstrip('/')}/?invite_token={raw_token}"
    background_tasks.add_task(
        dispatch_invite_email_task,
        invite_id=invite.id,
        tenant_id=None,
        to=request.email,
        tenant_name=request.tenant_name,
        invite_url=invite_url,
        role="owner",
        expires_at=expires_at.isoformat(),
        actor_id=UUID(current_superadmin["sub"]),
    )

    return TenantAdminInviteResponse(
        invite_id=str(invite.id),
        invite_url=invite_url,
        expires_at=expires_at,
    )


@router.post("/tenant-admins/invites/{invite_id}/resend", response_model=TenantAdminInviteResponse)
async def resend_tenant_admin_invite(
    invite_id: UUID,
    background_tasks: BackgroundTasks,
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> TenantAdminInviteResponse:
    """Rotate token and resend a pending tenant_admin invite email."""
    invite = await db.get(Invite, invite_id)
    if not invite or invite.invite_type != InviteType.tenant_admin:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found",
        )

    if invite.status != InviteStatus.pending.value:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite is no longer pending",
        )

    if invite.expires_at < datetime.now(timezone.utc):
        invite.status = InviteStatus.expired.value
        await db.flush()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite expired",
        )

    if not invite.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invite has no target email address",
        )

    raw_token = generate_token_hash()
    invite.token_hash = hash_token(raw_token)
    invite.email_status = InviteEmailStatus.pending.value
    invite.email_last_error = None
    await db.flush()

    invite_url = f"{settings.frontend_url.rstrip('/')}/?invite_token={raw_token}"
    background_tasks.add_task(
        dispatch_invite_email_task,
        invite_id=invite.id,
        tenant_id=None,
        to=invite.email,
        tenant_name=invite.tenant_name or "",
        invite_url=invite_url,
        role=invite.role,
        expires_at=invite.expires_at.isoformat(),
        actor_id=UUID(current_superadmin["sub"]),
    )

    return TenantAdminInviteResponse(
        invite_id=str(invite.id),
        invite_url=invite_url,
        expires_at=invite.expires_at,
    )


@router.get("/tenant-admins/invites", response_model=dict)
async def list_tenant_admin_invites(
    skip: int = 0,
    limit: int = 50,
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> dict:
    """List all tenant_admin invites."""
    stmt = (
        select(Invite)
        .where(Invite.invite_type == InviteType.tenant_admin)
        .order_by(Invite.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    count_stmt = select(func.count()).select_from(Invite).where(Invite.invite_type == InviteType.tenant_admin)

    result = await db.execute(stmt)
    invites = result.scalars().all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    return {
        "invites": [
            {
                "id": str(invite.id),
                "email": invite.email,
                "tenant_name": invite.tenant_name,
                "tenant_slug": invite.tenant_slug,
                "status": invite.status,
                "expires_at": invite.expires_at,
                "created_at": invite.created_at,
            }
            for invite in invites
        ],
        "total": total,
    }


@router.get("/tenants", response_model=TenantListResponse)
async def list_tenants(
    skip: int = 0,
    limit: int = 50,
    status_filter: str = "active",
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> TenantListResponse:
    """List all tenants with stats."""
    stmt = select(Tenant).where(Tenant.deleted_at.is_(None))
    if status_filter != "all":
        stmt = stmt.where(Tenant.status == status_filter)

    stmt = stmt.order_by(Tenant.created_at.desc()).offset(skip).limit(limit)
    count_stmt = select(func.count()).select_from(Tenant).where(Tenant.deleted_at.is_(None))
    if status_filter != "all":
        count_stmt = count_stmt.where(Tenant.status == status_filter)

    result = await db.execute(stmt)
    tenants = result.scalars().all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    tenant_responses = []
    for tenant in tenants:
        # Count users
        user_count_stmt = select(func.count()).select_from(TenantMember).where(
            TenantMember.tenant_id == tenant.id,
            TenantMember.deleted_at.is_(None),
        )
        user_count_result = await db.execute(user_count_stmt)
        user_count = user_count_result.scalar_one()

        # Count documents
        doc_count_stmt = select(func.count()).select_from(Document).where(
            Document.tenant_id == tenant.id,
            Document.deleted_at.is_(None),
        )
        doc_count_result = await db.execute(doc_count_stmt)
        doc_count = doc_count_result.scalar_one()

        tenant_responses.append(
            TenantResponse(
                id=str(tenant.id),
                name=tenant.name,
                slug=tenant.slug,
                status=tenant.status.value if hasattr(tenant.status, "value") else str(tenant.status),
                created_at=tenant.created_at,
                user_count=user_count,
                document_count=doc_count,
            )
        )

    return TenantListResponse(tenants=tenant_responses, total=total)


@router.get("/tenants/{tenant_id}", response_model=TenantResponse)
async def get_tenant(
    tenant_id: UUID,
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> TenantResponse:
    """Get tenant details with stats."""
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    user_count_stmt = select(func.count()).select_from(TenantMember).where(
        TenantMember.tenant_id == tenant.id,
        TenantMember.deleted_at.is_(None),
    )
    user_count_result = await db.execute(user_count_stmt)
    user_count = user_count_result.scalar_one()

    doc_count_stmt = select(func.count()).select_from(Document).where(
        Document.tenant_id == tenant.id,
        Document.deleted_at.is_(None),
    )
    doc_count_result = await db.execute(doc_count_stmt)
    doc_count = doc_count_result.scalar_one()

    return TenantResponse(
        id=str(tenant.id),
        name=tenant.name,
        slug=tenant.slug,
        status=tenant.status.value if hasattr(tenant.status, "value") else str(tenant.status),
        created_at=tenant.created_at,
        user_count=user_count,
        document_count=doc_count,
    )


@router.patch("/tenants/{tenant_id}", response_model=TenantResponse)
async def update_tenant(
    tenant_id: UUID,
    request: TenantUpdateRequest,
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> TenantResponse:
    """Update tenant status (active/suspended/deleted)."""
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    tenant.status = request.status
    if request.status == "deleted":
        tenant.deleted_at = datetime.now(timezone.utc)

    await db.flush()

    return TenantResponse(
        id=str(tenant.id),
        name=tenant.name,
        slug=tenant.slug,
        status=tenant.status,
        created_at=tenant.created_at,
    )


@router.delete("/tenants/{tenant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tenant(
    tenant_id: UUID,
    force: bool = False,
    current_superadmin: dict = Depends(get_current_superadmin),
    db: AsyncSession = Depends(get_platform_db),
) -> None:
    """Delete tenant (soft delete by default, hard delete with force=true)."""
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    if force:
        # Hard delete - cascade will handle related records
        await db.delete(tenant)
    else:
        # Soft delete
        tenant.status = "deleted"
        tenant.deleted_at = datetime.now(timezone.utc)

    await db.flush()