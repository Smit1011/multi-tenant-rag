from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.config import get_settings
from app.core.rate_limit import invite_rate_limit
from app.core.security import hash_token, generate_token_hash
from app.repositories.user import InviteRepository, TenantRepository, UserRepository
from app.schemas.invite import (
    InviteAcceptRequest,
    InviteCreateRequest,
    InviteListResponse,
    InvitePreviewResponse,
    InviteResponse,
)
from app.services.audit import audit_log
from app.services.email import EmailService
from app.services.email_provider import get_email_provider
from app.models.invite import InviteStatus

router = APIRouter(prefix="/tenants", tags=["invites"])
settings = get_settings()


def _invite_to_response(invite: Invite) -> InviteResponse:
    return InviteResponse(
        id=str(invite.id),
        tenant_id=str(invite.tenant_id),
        email=invite.email,
        role=invite.role,
        group_id=str(invite.group_id) if invite.group_id else None,
        max_uses=invite.max_uses,
        used_count=invite.used_count,
        expires_at=invite.expires_at,
        revoked_at=invite.revoked_at,
        status=invite.status,
        created_at=invite.created_at,
    )


@router.post("/{tenant_id}/invites", response_model=InviteResponse, status_code=status.HTTP_201_CREATED)
async def create_invite(
    tenant_id: UUID,
    request: InviteCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InviteResponse:
    tenant_repo = TenantRepository(db)
    invite_repo = InviteRepository(db)
    email_service = EmailService(get_email_provider(), settings.smtp_from)

    # Verify tenant exists and user has permission (owner/admin)
    tenant = await tenant_repo.get_by_id(tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    if current_user["tenant_id"] != str(tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot create invites for other tenants",
        )

    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can create invites",
        )

    # Generate token
    raw_token = generate_token_hash()
    token_hash = hash_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=request.expires_in_hours)

    invite = await invite_repo.create(
        tenant_id=tenant_id,
        token_hash=token_hash,
        expires_at=expires_at,
        created_by=UUID(current_user["sub"]),
        email=request.email,
        role=request.role,
        group_id=UUID(request.group_id) if request.group_id else None,
        max_uses=request.max_uses,
    )

    # Send email if email provided
    if request.email:
        invite_url = f"{settings.frontend_url}/auth/invites/{raw_token}"
        await email_service.send_invite(
            to=request.email,
            tenant_name=tenant.name,
            invite_url=invite_url,
            role=request.role,
            expires_at=expires_at.isoformat(),
        )

    return _invite_to_response(invite)


@router.get("/{tenant_id}/invites", response_model=InviteListResponse)
async def list_invites(
    tenant_id: UUID,
    skip: int = 0,
    limit: int = 50,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InviteListResponse:
    invite_repo = InviteRepository(db)

    if current_user["tenant_id"] != str(tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot list invites for other tenants",
        )

    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can list invites",
        )

    invites, total = await invite_repo.list_by_tenant(tenant_id, skip, limit)

    return InviteListResponse(
        invites=[_invite_to_response(invite) for invite in invites],
        total=total,
    )


@router.delete("/{tenant_id}/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(
    tenant_id: UUID,
    invite_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    invite_repo = InviteRepository(db)

    if current_user["tenant_id"] != str(tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot revoke invites for other tenants",
        )

    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can revoke invites",
        )

    invite = await invite_repo.get_by_id(invite_id)
    if not invite or invite.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found",
        )

    await invite_repo.revoke(invite)


@router.get("/auth/invites/{token}", response_model=InvitePreviewResponse)
async def preview_invite(
    token: str,
    db: AsyncSession = Depends(get_db),
) -> InvitePreviewResponse:
    from app.models.invite import InviteType

    invite_repo = InviteRepository(db)
    tenant_repo = TenantRepository(db)

    token_hash = hash_token(token)
    invite = await invite_repo.get_by_token_hash(token_hash)

    if not invite:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid invite token",
        )

    if invite.status != InviteStatus.pending.value:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite no longer available",
        )

    if invite.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite expired",
        )

    if invite.used_count >= invite.max_uses:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite usage limit reached",
        )

    # For tenant_admin invites, tenant may not exist yet - use invite fields
    tenant_name = invite.tenant_name
    tenant_slug = invite.tenant_slug
    if invite.invite_type == InviteType.tenant_admin:
        tenant_id = f"pending-{invite.tenant_slug}"
    else:
        tenant_id = str(invite.tenant_id) if invite.tenant_id else ""

    if invite.invite_type != InviteType.tenant_admin:
        tenant = await tenant_repo.get_by_id(invite.tenant_id)
        if not tenant:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tenant not found",
            )
        tenant_name = tenant.name
        tenant_slug = tenant.slug
        tenant_id = str(tenant.id)

    group_name = None
    if invite.group_id:
        from app.models.group import Group
        group = await db.get(Group, invite.group_id)
        if group:
            group_name = group.name

    return InvitePreviewResponse(
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        tenant_slug=tenant_slug,
        role=invite.role,
        email=invite.email,
        group_name=group_name,
        expires_at=invite.expires_at,
        max_uses=invite.max_uses,
        used_count=invite.used_count,
    )


@router.post("/auth/invites/accept", response_model=dict)
@invite_rate_limit
async def accept_invite(
    request: Request,
    accept_request: InviteAcceptRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    from app.repositories.user import UserRepository, TenantMemberRepository, RefreshTokenRepository, TenantRepository
    from app.core.security import create_access_token, create_refresh_token, hash_password
    from app.models.invite import InviteType
    from sqlalchemy import text

    invite_repo = InviteRepository(db)
    user_repo = UserRepository(db)
    member_repo = TenantMemberRepository(db)
    refresh_repo = RefreshTokenRepository(db)
    tenant_repo = TenantRepository(db)

    token_hash = hash_token(accept_request.token)
    invite = await invite_repo.get_by_token_hash(token_hash)

    if not invite:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid invite token",
        )

    if invite.status != InviteStatus.pending.value:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite no longer available",
        )

    if invite.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite expired",
        )

    if invite.used_count >= invite.max_uses:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite usage limit reached",
        )

    # For tenant_admin invites, create tenant if not exists
    tenant_id = invite.tenant_id
    if invite.invite_type == InviteType.tenant_admin:
        # Use advisory lock to prevent concurrent tenant creation for same slug
        lock_key = hash(invite.tenant_slug) % 2147483647  # 32-bit signed int
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})

        # Check if tenant already exists by slug
        existing_tenant = await tenant_repo.get_by_slug(invite.tenant_slug)
        if existing_tenant:
            tenant_id = existing_tenant.id
        else:
            # Create new tenant
            new_tenant = await tenant_repo.create(invite.tenant_name, invite.tenant_slug)
            tenant_id = new_tenant.id
            # Update invite with actual tenant_id
            invite.tenant_id = tenant_id
            await db.flush()

    # Find or create user
    user = None
    if invite.email:
        user = await user_repo.get_by_email(invite.email)

    if not user:
        user = await user_repo.create(
            email=invite.email or f"user_{uuid4().hex[:8]}@placeholder.local",
            password_hash=hash_password(accept_request.password),
            full_name=accept_request.full_name,
        )
    else:
        # Update password if placeholder
        if user.password_hash.startswith("placeholder"):
            user.password_hash = hash_password(accept_request.password)
        if not user.full_name:
            user.full_name = accept_request.full_name

    # Create membership
    existing_member = await member_repo.get_by_user_tenant(user.id, tenant_id)
    if existing_member:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already a member of this tenant",
        )

    clearance_map = {"owner": 3, "admin": 2, "member": 1}
    member = await member_repo.create(
        user_id=user.id,
        tenant_id=tenant_id,
        role=invite.role,
        clearance=clearance_map.get(invite.role, 1),
    )

    # Consume invite
    await invite_repo.consume_use(invite)

    # Create tokens
    from app.services.identity import resolve_identity
    identity = await resolve_identity(db, user.id, tenant_id)

    family_id = uuid4()
    access_token, _ = create_access_token(
        user_id=str(user.id),
        tenant_id=str(tenant_id),
        roles=identity.roles,
        groups=identity.groups,
        clearance=identity.clearance,
        membership_status=identity.membership_status,
        acl_version=identity.acl_version,
        permission_version=identity.permission_version,
    )
    refresh_token, _ = create_refresh_token(
        user_id=str(user.id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )
    refresh_hash = hash_token(refresh_token)
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
    await refresh_repo.create(user.id, tenant_id, refresh_hash, family_id, expires_at)

        # Audit log: invite accept
    await audit_log(
        db=db,
        tenant_id=tenant_id,
        user_id=user.id,
        event_type="invite.accept",
        request_id=uuid4(),
        ip=None,
        metadata={
            "invite_id": str(invite.id),
            "invite_type": invite.invite_type.value,
            "role": invite.role,
        },
    )

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": settings.access_token_expire_minutes * 60,
    }
