from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.config import get_settings
from app.core.rate_limit import invite_rate_limit
from app.core.security import hash_token, generate_token_hash
from app.models.group import Group, GroupMember
from app.models.invite import Invite, InviteEmailStatus, InviteStatus
from app.repositories.user import InviteRepository, TenantRepository, UserRepository
from app.schemas.invite import (
    InviteAcceptRequest,
    InviteCreateRequest,
    InviteListResponse,
    InvitePreviewResponse,
    InviteResponse,
)
from app.services.audit import audit_log, log_audit_event
from app.services.email import dispatch_invite_email_task

router = APIRouter(prefix="/tenants", tags=["invites"])
settings = get_settings()


def _require_invite_admin(current_user: dict, tenant_id: UUID) -> UUID:
    if current_user.get("tenant_id") != str(tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot manage invites for other tenants",
        )
    if current_user.get("membership_status", "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive membership cannot manage invites",
        )
    if not any(r in ("owner", "admin") for r in current_user.get("roles", [])):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can manage invites",
        )
    return UUID(current_user["sub"])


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
        email_status=getattr(invite, "email_status", InviteEmailStatus.pending.value),
        email_sent_at=getattr(invite, "email_sent_at", None),
    )


@router.post("/{tenant_id}/invites", response_model=InviteResponse, status_code=status.HTTP_201_CREATED)
async def create_invite(
    tenant_id: UUID,
    request: InviteCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InviteResponse:
    actor_id = _require_invite_admin(current_user, tenant_id)
    tenant_repo = TenantRepository(db)
    invite_repo = InviteRepository(db)

    # Verify tenant exists
    tenant = await tenant_repo.get_by_id(tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    # Validate group belongs to this tenant if group_id is specified
    parsed_group_id: UUID | None = None
    if request.group_id:
        try:
            parsed_group_id = UUID(request.group_id)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid group_id",
            )
        group = await db.get(Group, parsed_group_id)
        if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Group not found in this tenant",
            )

    # Generate cryptographically secure token and store only its hash
    raw_token = generate_token_hash()
    token_hash = hash_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=request.expires_in_hours)

    invite = await invite_repo.create(
        tenant_id=tenant_id,
        token_hash=token_hash,
        expires_at=expires_at,
        created_by=actor_id,
        email=request.email,
        role=request.role,
        group_id=parsed_group_id,
        max_uses=request.max_uses,
    )

    await log_audit_event(
        db=db,
        tenant_id=tenant_id,
        user_id=actor_id,
        event_type="invite.created",
        request_id=uuid4(),
        ip=None,
        metadata={
            "invite_id": str(invite.id),
            "role": request.role,
            "has_email": bool(request.email),
            "group_id": str(parsed_group_id) if parsed_group_id else None,
            "max_uses": request.max_uses,
        },
    )

    response_obj = _invite_to_response(invite)
    tenant_name = tenant.name
    if isinstance(db, AsyncSession) and db.in_transaction():
        await db.commit()

    # Dispatch email asynchronously via BackgroundTasks after commit so the
    # transaction-level advisory lock is released before the background session runs.
    if request.email:
        invite_url = f"{settings.frontend_url.rstrip('/')}/?invite_token={raw_token}"
        background_tasks.add_task(
            dispatch_invite_email_task,
            invite_id=invite.id,
            tenant_id=tenant_id,
            to=request.email,
            tenant_name=tenant_name,
            invite_url=invite_url,
            role=request.role,
            expires_at=expires_at.isoformat(),
            actor_id=actor_id,
        )

    return response_obj


@router.get("/{tenant_id}/invites", response_model=InviteListResponse)
async def list_invites(
    tenant_id: UUID,
    skip: int = 0,
    limit: int = 50,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InviteListResponse:
    _require_invite_admin(current_user, tenant_id)
    invite_repo = InviteRepository(db)

    invites, total = await invite_repo.list_by_tenant(tenant_id, skip, limit)

    return InviteListResponse(
        invites=[_invite_to_response(invite) for invite in invites],
        total=total,
    )


@router.post("/{tenant_id}/invites/{invite_id}/resend", response_model=InviteResponse)
async def resend_invite(
    tenant_id: UUID,
    invite_id: UUID,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InviteResponse:
    actor_id = _require_invite_admin(current_user, tenant_id)
    invite_repo = InviteRepository(db)
    tenant_repo = TenantRepository(db)

    invite = await invite_repo.get_by_id(invite_id)
    if not invite or invite.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found",
        )

    if invite.status != InviteStatus.pending.value:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite no longer available",
        )

    if invite.expires_at < datetime.now(timezone.utc):
        invite.status = InviteStatus.expired.value
        await log_audit_event(
            db=db,
            tenant_id=tenant_id,
            user_id=actor_id,
            event_type="invite.expired",
            request_id=uuid4(),
            ip=None,
            metadata={"invite_id": str(invite.id)},
        )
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

    tenant = await tenant_repo.get_by_id(tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    # Mint a fresh token and rotate token_hash since raw tokens are never stored
    raw_token = generate_token_hash()
    invite.token_hash = hash_token(raw_token)
    invite.email_status = InviteEmailStatus.pending.value
    invite.email_last_error = None
    await log_audit_event(
        db=db,
        tenant_id=tenant_id,
        user_id=actor_id,
        event_type="invite.resent",
        request_id=uuid4(),
        ip=None,
        metadata={"invite_id": str(invite.id), "role": invite.role},
    )
    await db.flush()

    response_obj = _invite_to_response(invite)
    tenant_name = tenant.name
    if isinstance(db, AsyncSession) and db.in_transaction():
        await db.commit()

    invite_url = f"{settings.frontend_url.rstrip('/')}/?invite_token={raw_token}"
    background_tasks.add_task(
        dispatch_invite_email_task,
        invite_id=invite.id,
        tenant_id=tenant_id,
        to=invite.email,
        tenant_name=tenant_name,
        invite_url=invite_url,
        role=invite.role,
        expires_at=invite.expires_at.isoformat(),
        actor_id=actor_id,
    )

    return response_obj


@router.delete("/{tenant_id}/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(
    tenant_id: UUID,
    invite_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    actor_id = _require_invite_admin(current_user, tenant_id)
    invite_repo = InviteRepository(db)

    invite = await invite_repo.get_by_id(invite_id)
    if not invite or invite.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found",
        )

    await invite_repo.revoke(invite)
    await log_audit_event(
        db=db,
        tenant_id=tenant_id,
        user_id=actor_id,
        event_type="invite.revoked",
        request_id=uuid4(),
        ip=None,
        metadata={"invite_id": str(invite.id)},
    )


@router.get("/auth/invites/{token}", response_model=InvitePreviewResponse)
async def preview_invite(
    token: str,
    db: AsyncSession = Depends(get_db),
) -> InvitePreviewResponse:
    from app.db.session import platform_session_factory

    if isinstance(db, AsyncSession) and platform_session_factory is not None:
        async with platform_session_factory() as p_db:
            async with p_db.begin():
                return await _preview_invite_impl(p_db, token)
    return await _preview_invite_impl(db, token)


async def _preview_invite_impl(db: AsyncSession, token: str) -> InvitePreviewResponse:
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
        invite.status = InviteStatus.expired.value
        if invite.tenant_id:
            await log_audit_event(
                db=db,
                tenant_id=invite.tenant_id,
                user_id=None,
                event_type="invite.expired",
                request_id=uuid4(),
                ip=None,
                metadata={"invite_id": str(invite.id)},
            )
        await db.flush()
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
    from app.db.session import platform_session_factory, set_tenant_context

    if isinstance(db, AsyncSession) and platform_session_factory is not None:
        async with platform_session_factory() as p_db:
            async with p_db.begin():
                result, tenant_id, user_id, audit_meta = await _accept_invite_impl(
                    p_db, accept_request
                )
        if not db.in_transaction():
            await db.begin()
        await set_tenant_context(db, tenant_id)
        await audit_log(
            db=db,
            tenant_id=tenant_id,
            user_id=user_id,
            event_type="invite.accept",
            request_id=uuid4(),
            ip=None,
            metadata=audit_meta,
        )
        return result

    result, tenant_id, user_id, audit_meta = await _accept_invite_impl(db, accept_request)
    await audit_log(
        db=db,
        tenant_id=tenant_id,
        user_id=user_id,
        event_type="invite.accept",
        request_id=uuid4(),
        ip=None,
        metadata=audit_meta,
    )
    return result


async def _accept_invite_impl(
    db: AsyncSession, accept_request: InviteAcceptRequest
) -> tuple[dict, UUID, UUID, dict]:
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
    invite = await invite_repo.get_by_token_hash(token_hash, for_update=True)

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
        invite.status = InviteStatus.expired.value
        if invite.tenant_id:
            await log_audit_event(
                db=db,
                tenant_id=invite.tenant_id,
                user_id=None,
                event_type="invite.expired",
                request_id=uuid4(),
                ip=None,
                metadata={"invite_id": str(invite.id)},
            )
        await db.flush()
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite expired",
        )

    if invite.used_count >= invite.max_uses:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Invite usage limit reached",
        )

    # Enforce email binding when invitation is bound to a specific recipient
    if invite.email and accept_request.email:
        if accept_request.email.strip().lower() != invite.email.strip().lower():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invitation is bound to a different email address",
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

    # Atomically attach group membership if invite specifies a valid same-tenant group
    joined_group_id: str | None = None
    if invite.group_id:
        group = await db.get(Group, invite.group_id)
        if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invited group is invalid or belongs to another tenant",
            )
        existing_gm = await db.execute(
            select(GroupMember).where(
                GroupMember.group_id == invite.group_id,
                GroupMember.user_id == user.id,
                GroupMember.tenant_id == tenant_id,
            )
        )
        if not existing_gm.scalar_one_or_none():
            db.add(
                GroupMember(
                    group_id=invite.group_id,
                    user_id=user.id,
                    tenant_id=tenant_id,
                )
            )
            await db.flush()
        joined_group_id = str(invite.group_id)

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

    audit_meta = {
        "invite_id": str(invite.id),
        "invite_type": invite.invite_type.value,
        "role": invite.role,
        **({"group_id": joined_group_id} if joined_group_id else {}),
    }

    return (
        {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": settings.access_token_expire_minutes * 60,
        },
        tenant_id,
        user.id,
        audit_meta,
    )
