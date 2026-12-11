from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.config import get_settings
from app.core.rate_limit import auth_rate_limit
from app.core.security import (
    create_access_token,
    create_refresh_token,
    create_token_family,
    hash_password,
    hash_token,
    verify_password,
)
from app.repositories.user import (
    InviteRepository,
    PasswordResetTokenRepository,
    RefreshTokenRepository,
    TenantMemberRepository,
    TenantRepository,
    UserRepository,
)
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    MeResponse,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    SessionCookieRequest,
    SessionTicketRequest,
    SwitchTenantRequest,
    TenantMembershipResponse,
    TokenResponse,
)
from app.services.audit import audit_log
from app.services.email import EmailService
from app.services.email_provider import get_email_provider
from app.services.identity import get_user_tenants, resolve_identity
from app.models.tenant import MemberStatus

router = APIRouter(prefix="/auth", tags=["auth"])
settings = get_settings()
SYSTEM_TENANT_ID = UUID("00000000-0000-0000-0000-000000000000")

logger = logging.getLogger(__name__)


@router.post("/login", response_model=TokenResponse)
@auth_rate_limit
async def login(
    request: Request,
    login_request: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    user_repo = UserRepository(db)
    member_repo = TenantMemberRepository(db)
    refresh_repo = RefreshTokenRepository(db)

    user = await user_repo.get_by_email(login_request.email)
    if not user or not verify_password(login_request.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )

    # Get request_id and client IP for audit logging
    request_id = getattr(request.state, "request_id", uuid4())
    client_ip = request.client.host if request.client else None

    # Superadmin login - use system tenant ID with refresh token
    from app.db.session import set_tenant_context

    if user.is_superadmin:
        access_token, _ = create_access_token(
            user_id=str(user.id),
            tenant_id=str(SYSTEM_TENANT_ID),
            roles=["superadmin"],
            groups=[],
            clearance=3,
            membership_status="active",
            acl_version=1,
            permission_version=1,
        )
        family_id = uuid4()
        refresh_token, _ = create_refresh_token(
            user_id=str(user.id),
            tenant_id=str(SYSTEM_TENANT_ID),
            family_id=str(family_id),
        )
        refresh_hash = hash_token(refresh_token)
        expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
        if not db.in_transaction():
            await db.begin()
        await set_tenant_context(db, SYSTEM_TENANT_ID)
        await refresh_repo.create(user.id, SYSTEM_TENANT_ID, refresh_hash, family_id, expires_at)

        # Audit log: superadmin login
        await audit_log(
            db=db,
            tenant_id=SYSTEM_TENANT_ID,
            user_id=user.id,
            event_type="user.login",
            request_id=request_id,
            ip=client_ip,
            metadata={"roles": ["superadmin"], "tenant_slug": "system"},
        )

        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=settings.access_token_expire_minutes * 60,
        )

    # Issue 49 (D-11): Resolve tenant membership before executing tenant-protected queries.
    # tenant_members and tenants have FORCE ROW LEVEL SECURITY. We safely query memberships
    # via get_user_tenants (which uses platform_session_factory / BYPASSRLS when available).

    memberships = await get_user_tenants(db, user.id)
    if not memberships:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active tenant memberships",
        )

    if login_request.tenant_slug:
        target_membership = next((m for m in memberships if m["tenant_slug"] == login_request.tenant_slug), None)
        if not target_membership:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not an active member of this tenant",
            )
        tenant_id = UUID(target_membership["tenant_id"])
    else:
        # Use first active membership
        tenant_id = UUID(memberships[0]["tenant_id"])

    # Ensure transaction and set transaction-local tenant context BEFORE any tenant-scoped queries
    if not db.in_transaction():
        await db.begin()

    await set_tenant_context(db, tenant_id)

    # Resolve identity within active tenant context
    identity = await resolve_identity(db, user.id, tenant_id)
    if not identity:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Identity resolution failed",
        )

    # Create token family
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

    # Audit log: user login
    from app.db.session import set_tenant_context
    await set_tenant_context(db, tenant_id)

    await audit_log(
        db=db,
        tenant_id=tenant_id,
        user_id=user.id,
        event_type="user.login",
        request_id=request_id,
        ip=client_ip,
        metadata={"roles": identity.roles, "tenant_slug": identity.tenant_slug},
    )

    if db.in_transaction():
        await db.commit()

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: dict,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    from app.core.security import decode_token, verify_token_type, is_token_expired
    from app.schemas.auth import RefreshRequest

    try:
        refresh_req = RefreshRequest(**request)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid request",
        )

    refresh_repo = RefreshTokenRepository(db)
    user_repo = UserRepository(db)
    member_repo = TenantMemberRepository(db)

    payload = decode_token(refresh_req.refresh_token)
    if not payload or not verify_token_type(payload, "refresh") or is_token_expired(payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )

    # Ensure active transaction for atomic row locking and tenant-local context
    if not db.in_transaction():
        await db.begin()

    # Issue 43 (D-5): Refresh tokens are stored in the refresh_tokens table, which is protected by RLS.
    # Set transaction-local tenant context from the validated token payload before querying refresh_tokens.
    from app.db.session import set_tenant_context
    tenant_claim = payload.get("tenant_id")
    try:
        context_tenant_id = UUID(str(tenant_claim))
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid tenant claim in refresh token",
        )
    await set_tenant_context(db, context_tenant_id)

    token_hash = hash_token(refresh_req.refresh_token)
    stored_token = await refresh_repo.get_by_hash(token_hash, for_update=True)
    
    # Check for reuse (rotation) - check revoked tokens in the same family
    if not stored_token:
        # Token not found or already revoked - check if it's a reuse attempt
        existing_revoked_token = await refresh_repo.get_by_hash_any_status(token_hash, for_update=True)
        family_id = None
        if existing_revoked_token:
            family_id = existing_revoked_token.family_id
        else:
            try:
                family_id = UUID(str(payload.get("family_id", "")))
            except (ValueError, TypeError):
                family_id = None

        if family_id:
            reused_token = await refresh_repo.get_revoked_by_family(family_id)
            if reused_token:
                # Active token reuse detected! Immediately revoke ALL remaining active tokens in the family
                await refresh_repo.revoke_family(family_id)
                if db.in_transaction():
                    await db.commit()

                tenant_id_str = str(payload.get("tenant_id", ""))
                try:
                    tenant_id = UUID(tenant_id_str)
                except Exception:
                    tenant_id = SYSTEM_TENANT_ID
                try:
                    user_id = UUID(str(payload.get("sub", "")))
                except Exception:
                    user_id = None

                await audit_log(
                    db=db,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    event_type="token.reuse_detected",
                    request_id=uuid4(),
                    ip=None,
                    metadata={"family_id": str(family_id)},
                )
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token reuse detected, family revoked",
                )

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token not found or revoked",
        )

    user = await user_repo.get_by_id(UUID(payload["sub"]))
    if not user or not user.is_active or user.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    tenant_id_str = str(payload.get("tenant_id", ""))
    is_superadmin_session = (tenant_id_str == str(SYSTEM_TENANT_ID) and user.is_superadmin)

    if is_superadmin_session:
        tenant_id = SYSTEM_TENANT_ID
        roles = ["superadmin"]
        groups = []
        clearance = 3
        membership_status = "active"
        acl_version = 1
        permission_version = 1
        tenant_slug = "system"
    else:
        target_tenant_id = UUID(tenant_id_str)
        member = await member_repo.get_by_user_tenant(user.id, target_tenant_id)
        if not member or member.status != MemberStatus.active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No active membership",
            )

        identity = await resolve_identity(db, user.id, target_tenant_id)
        if not identity:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Identity resolution failed",
            )
        tenant_id = identity.tenant_id
        roles = identity.roles
        groups = identity.groups
        clearance = identity.clearance
        membership_status = identity.membership_status
        acl_version = identity.acl_version
        permission_version = identity.permission_version
        tenant_slug = identity.tenant_slug

    # Rotate refresh token - preserve family ID for rotation lineage and reuse detection
    family_id = stored_token.family_id

    # Mark old token as rotated
    from sqlalchemy import func
    stored_token.rotated_at = func.now()
    stored_token.revoked_at = func.now()

    # Create new access token
    access_token, _ = create_access_token(
        user_id=str(user.id),
        tenant_id=str(tenant_id),
        roles=roles,
        groups=groups,
        clearance=clearance,
        membership_status=membership_status,
        acl_version=acl_version,
        permission_version=permission_version,
    )

    # Create new refresh token with the same family_id
    refresh_token, _ = create_refresh_token(
        user_id=str(user.id),
        tenant_id=str(tenant_id),
        family_id=str(family_id),
    )
    refresh_hash = hash_token(refresh_token)
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
    await refresh_repo.create(user.id, tenant_id, refresh_hash, family_id, expires_at)

    # Audit log: token refresh
    from app.db.session import set_tenant_context
    await set_tenant_context(db, tenant_id)

    await audit_log(
        db=db,
        tenant_id=tenant_id,
        user_id=user.id,
        event_type="token.refresh",
        request_id=uuid4(),
        ip=None,
        metadata={"roles": roles, "tenant_slug": tenant_slug},
    )

    if db.in_transaction():
        await db.commit()

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
    )


@router.post("/logout")
async def logout(
    request: dict,
    request_obj: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    from app.core.security import decode_token, hash_token
    from app.db.session import set_tenant_context

    refresh_token = request.get("refresh_token")
    if not refresh_token:
        return {"detail": "Logged out"}

    payload = decode_token(refresh_token)
    if not payload:
        return {"detail": "Logged out"}

    # Issue 44 (D-6): Refresh tokens are protected by RLS on tenant_id.
    # Set transaction-local tenant context before querying or revoking refresh_tokens.
    tenant_claim = payload.get("tenant_id")
    try:
        tenant_id = UUID(str(tenant_claim)) if tenant_claim else SYSTEM_TENANT_ID
    except (ValueError, TypeError):
        tenant_id = SYSTEM_TENANT_ID

    if not db.in_transaction():
        await db.begin()

    await set_tenant_context(db, tenant_id)

    token_hash = hash_token(refresh_token)
    refresh_repo = RefreshTokenRepository(db)
    stored_token = await refresh_repo.get_by_hash(token_hash, for_update=True)
    
    user_id = None
    if "sub" in payload:
        try:
            user_id = UUID(str(payload["sub"]))
        except (ValueError, TypeError):
            user_id = None

    all_devices = bool(request.get("all_devices", False))

    # Issue 45 (D-7): Correct token and family logout revocation.
    # If all_devices is requested, revoke all active tokens for this user in this tenant.
    # Otherwise, revoke the token family (terminating the active session lineage) or single token.
    if all_devices and user_id:
        await refresh_repo.revoke_user_tokens(user_id)
    elif stored_token:
        # Revoke entire token family for this session to invalidate any rotated descendants/ancestors
        await refresh_repo.revoke_family(stored_token.family_id)
    elif "family_id" in payload:
        try:
            fam_id = UUID(str(payload["family_id"]))
            await refresh_repo.revoke_family(fam_id)
        except (ValueError, TypeError):
            pass

    # Audit log: user logout
    request_id = getattr(request_obj.state, "request_id", uuid4())
    client_ip = request_obj.client.host if request_obj.client else None

    if user_id:
        await audit_log(
            db=db,
            tenant_id=tenant_id,
            user_id=user_id,
            event_type="user.logout",
            request_id=request_id,
            ip=client_ip,
            metadata={"all_devices": all_devices},
        )

    if db.in_transaction():
        await db.commit()

    return {"detail": "Logged out"}


@router.post("/switch-tenant", response_model=TokenResponse)
async def switch_tenant(
    request: SwitchTenantRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    refresh_repo = RefreshTokenRepository(db)

    user_id = UUID(current_user["sub"])
    memberships = await get_user_tenants(db, user_id)
    target_membership = next((m for m in memberships if m["tenant_slug"] == request.tenant_slug), None)

    if not target_membership:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this tenant",
        )

    target_tenant_id = UUID(target_membership["tenant_id"])

    # Revoke old refresh token if provided
    if request.refresh_token:
        old_refresh_hash = hash_token(request.refresh_token)
        old_token = await refresh_repo.get_by_hash(old_refresh_hash)
        if old_token:
            old_token.revoked_at = datetime.now(timezone.utc)
            await db.flush()

    # Set transaction-local tenant context to target tenant before resolving identity and creating tokens
    from app.db.session import set_tenant_context
    if not db.in_transaction():
        await db.begin()
    await set_tenant_context(db, target_tenant_id)

    identity = await resolve_identity(db, user_id, target_tenant_id)
    if not identity:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Identity resolution failed",
        )

    family_id = uuid4()
    access_token, _ = create_access_token(
        user_id=str(identity.user_id),
        tenant_id=str(identity.tenant_id),
        roles=identity.roles,
        groups=identity.groups,
        clearance=identity.clearance,
        membership_status=identity.membership_status,
        acl_version=identity.acl_version,
        permission_version=identity.permission_version,
    )
    refresh_token, _ = create_refresh_token(
        user_id=str(identity.user_id),
        tenant_id=str(identity.tenant_id),
        family_id=str(family_id),
    )
    refresh_hash = hash_token(refresh_token)
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
    await refresh_repo.create(identity.user_id, identity.tenant_id, refresh_hash, family_id, expires_at)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
    )


@router.get("/me", response_model=MeResponse)
async def get_me(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MeResponse:
    from app.repositories.user import UserRepository

    user_repo = UserRepository(db)
    user = await user_repo.get_by_id(UUID(current_user["sub"]))
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    memberships = await get_user_tenants(db, user.id)

    current_tenant_id = current_user.get("tenant_id")
    current_membership = None
    if current_tenant_id:
        for m in memberships:
            if m["tenant_id"] == current_tenant_id:
                current_membership = m
                break

    return MeResponse(
        user_id=str(user.id),
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        tenant_id=current_membership["tenant_id"] if current_membership else None,
        tenant_name=current_membership["tenant_name"] if current_membership else None,
        tenant_slug=current_membership["tenant_slug"] if current_membership else None,
        role=current_membership["role"] if current_membership else None,
        clearance=current_membership["clearance"] if current_membership else None,
        groups=current_user.get("groups", []),
        memberships=[TenantMembershipResponse(**m) for m in memberships],
    )


@router.post("/password/forgot", status_code=status.HTTP_202_ACCEPTED)
@auth_rate_limit
async def request_password_reset(
    request: Request,
    body: PasswordResetRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    user_repo = UserRepository(db)
    reset_repo = PasswordResetTokenRepository(db)
    email_service = EmailService(get_email_provider(), settings.smtp_from)

    user = await user_repo.get_by_email(body.email)
    if not user:
        return {"detail": "If the email exists, a reset code has been sent"}

    raw_code = f"{secrets.randbelow(1_000_000):06d}"
    token_hash = hash_token(raw_code)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)
    await reset_repo.create(user.id, token_hash, expires_at)

    # Send 6-digit reset code in email; frontend will POST it in body (not URL)
    reset_url = f"{settings.frontend_url}/auth/reset-password"
    await email_service.send_password_reset(user.email, reset_url, expires_at.isoformat(), raw_code)

    return {"detail": "If the email exists, a reset code has been sent"}


# Issue 48 (D-10): Resolved duplicate /password/reset routes.
# /password/forgot is the canonical endpoint for requesting a reset email.
# /password/reset is the canonical endpoint for confirming a password reset with token.
# /password/reset/confirm is retained as a compatibility alias pointing to confirm_password_reset.
@router.post("/password/reset", status_code=status.HTTP_200_OK)
async def confirm_password_reset(
    request: PasswordResetConfirmRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    user_repo = UserRepository(db)
    reset_repo = PasswordResetTokenRepository(db)
    refresh_repo = RefreshTokenRepository(db)

    token_hash = hash_token(request.token.strip())
    reset_token = await reset_repo.get_by_hash(token_hash)
    if not reset_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset code",
        )

    if reset_token.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset code expired",
        )

    user = await user_repo.get_by_id(reset_token.user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    if not db.in_transaction():
        await db.begin()

    from app.db.session import set_tenant_context
    await set_tenant_context(db, SYSTEM_TENANT_ID)

    user.password_hash = hash_password(request.password)
    await reset_repo.mark_used(reset_token)

    await refresh_repo.revoke_user_tokens(user.id)

    # Audit log: password reset confirmed
    await audit_log(
        db=db,
        tenant_id=SYSTEM_TENANT_ID,
        user_id=user.id,
        event_type="user.password_reset_confirmed",
        request_id=uuid4(),
        ip=None,
        metadata={"revoked_sessions": True},
    )

    if db.in_transaction():
        await db.commit()

    return {"detail": "Password reset successful"}


@router.post("/password/reset/confirm", status_code=status.HTTP_200_OK)
async def confirm_password_reset_alias(
    request: PasswordResetConfirmRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Alias for /password/reset for compatibility."""
    return await confirm_password_reset(request, db)


@router.post("/password/change", status_code=status.HTTP_200_OK)
async def change_password(
    request: ChangePasswordRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    user_repo = UserRepository(db)
    refresh_repo = RefreshTokenRepository(db)

    user = await user_repo.get_by_id(UUID(current_user["sub"]))
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    if not verify_password(request.current_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password incorrect",
        )

    if not db.in_transaction():
        await db.begin()

    user.password_hash = hash_password(request.new_password)

    # Issue 47 (D-9): Revoke existing refresh tokens/sessions after password change
    await refresh_repo.revoke_user_tokens(user.id)

    # Audit log: password changed
    tenant_id_str = current_user.get("tenant_id")
    try:
        tenant_id = UUID(tenant_id_str) if tenant_id_str else SYSTEM_TENANT_ID
    except (ValueError, TypeError):
        tenant_id = SYSTEM_TENANT_ID

    from app.db.session import set_tenant_context
    await set_tenant_context(db, tenant_id)

    await audit_log(
        db=db,
        tenant_id=tenant_id,
        user_id=user.id,
        event_type="user.password_changed",
        request_id=uuid4(),
        ip=None,
        metadata={"revoked_sessions": True},
    )

    if db.in_transaction():
        await db.commit()

    return {"detail": "Password changed successfully"}


@router.get("/sessions", response_model=list[dict])
async def list_sessions(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """List active sessions for the current user."""
    from app.repositories.user import RefreshTokenRepository
    from app.models.user import RefreshToken
    from sqlalchemy import select

    refresh_repo = RefreshTokenRepository(db)
    user_id = UUID(current_user["sub"])
    tenant_id = UUID(current_user["tenant_id"])

    stmt = select(RefreshToken).where(
        RefreshToken.user_id == user_id,
        RefreshToken.tenant_id == tenant_id,
        RefreshToken.revoked_at.is_(None),
    )
    result = await db.execute(stmt)
    tokens = result.scalars().all()

    return [
        {
            "id": str(t.id),
            "created_at": t.created_at.isoformat(),
            "expires_at": t.expires_at.isoformat(),
            "revoked_at": t.revoked_at.isoformat() if t.revoked_at else None,
        }
        for t in tokens
    ]


SESSION_COOKIE_NAME = "rag_refresh_token"


@router.post("/session-ticket", status_code=status.HTTP_200_OK)
async def create_session_ticket(
    body: "SessionTicketRequest",
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Issue a short-lived signed ticket so the browser can set an HttpOnly refresh cookie."""
    import jwt
    from app.db.session import set_tenant_context

    if current_user.get("tenant_id"):
        await set_tenant_context(db, UUID(current_user["tenant_id"]))

    refresh_repo = RefreshTokenRepository(db)
    token_record = await refresh_repo.get_by_hash(hash_token(body.refresh_token))
    if (
        not token_record
        or str(token_record.user_id) != str(current_user["sub"])
        or token_record.revoked_at is not None
        or token_record.expires_at < datetime.now(timezone.utc)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    now = datetime.now(timezone.utc)
    payload = {
        "type": "session_cookie_ticket",
        "sub": str(current_user["sub"]),
        "rt": body.refresh_token,
        "iat": now,
        "exp": now + timedelta(seconds=60),
    }
    ticket = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return {"ticket": ticket}


@router.post("/session-cookie", status_code=status.HTTP_200_OK)
async def set_session_cookie(
    body: "SessionCookieRequest",
    response: Response,
) -> dict[str, str]:
    """Exchange a short-lived signed ticket for an HttpOnly refresh-token cookie."""
    import jwt

    try:
        payload = jwt.decode(
            body.ticket,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session ticket",
        ) from exc

    if payload.get("type") != "session_cookie_ticket" or not payload.get("rt"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session ticket",
        )

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=str(payload["rt"]),
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        max_age=settings.refresh_token_expire_days * 86400,
        path="/",
    )
    return {"status": "ok"}


@router.delete("/session-cookie", status_code=status.HTTP_200_OK)
async def clear_session_cookie(response: Response) -> dict[str, str]:
    """Clear the HttpOnly refresh-token cookie on logout."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
    )
    return {"status": "cleared"}