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
            refresh_token, _ = create_refresh_token(
                user_id=str(user.id),
                tenant_id=str(SYSTEM_TENANT_ID),
                family_id=str(uuid4()),
            )
            refresh_hash = hash_token(refresh_token)
            expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
            await refresh_repo.create(user.id, SYSTEM_TENANT_ID, refresh_hash, uuid4(), expires_at)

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

        # If tenant_slug provided, use that tenant; else need to handle multi-tenant
        if login_request.tenant_slug:
            tenant_repo = TenantRepository(db)
            tenant = await tenant_repo.get_by_slug(login_request.tenant_slug)
            if not tenant:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Tenant not found",
                )
            member = await member_repo.get_by_user_tenant(user.id, tenant.id)
            if not member:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Not a member of this tenant",
                )
            tenant_id = tenant.id
        else:
            # Get first active membership
            memberships = await get_user_tenants(db, user.id)
            if not memberships:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="No active tenant memberships",
                )
            tenant_id = UUID(memberships[0]["tenant_id"])
            member = await member_repo.get_by_user_tenant(user.id, tenant_id)
            if not member:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Membership not found",
                )

        # Resolve identity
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
        await audit_log(
            db=db,
            tenant_id=tenant_id,
            user_id=user.id,
            event_type="user.login",
            request_id=request_id,
            ip=client_ip,
            metadata={"roles": identity.roles, "tenant_slug": identity.tenant_slug},
        )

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

        token_hash = hash_token(refresh_req.refresh_token)
        stored_token = await refresh_repo.get_by_hash(token_hash)
        
        # Check for reuse (rotation) - also check revoked tokens in the same family
        if stored_token:
            # Valid token found, proceed with rotation
            pass
        else:
            # Token not found or revoked - check if it's a reuse attempt
            # Look for any token in the same family (by decoding the token to get family_id)
            family_id = UUID(payload.get("family_id", ""))
            if family_id:
                reused_token = await refresh_repo.get_revoked_by_family(family_id)
                if reused_token:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Token reuse detected, family revoked",
                    )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token not found or revoked",
            )

        user = await user_repo.get_by_id(UUID(payload["sub"]))
        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found or inactive",
            )

        member = await member_repo.get_by_user_tenant(user.id, UUID(payload["tenant_id"]))
        if not member or member.status != MemberStatus.active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No active membership",
            )

        # Rotate refresh token
        old_family_id = stored_token.family_id
        new_family_id = uuid4()

        identity = await resolve_identity(db, user.id, UUID(payload["tenant_id"]))
        if not identity:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Identity resolution failed",
            )

        # Mark old token as rotated
        from sqlalchemy import func
        stored_token.rotated_at = func.now()
        stored_token.revoked_at = func.now()

        # Create new access token
        access_token, _ = create_access_token(
            user_id=str(user.id),
            tenant_id=str(identity.tenant_id),
            roles=identity.roles,
            groups=identity.groups,
            clearance=identity.clearance,
            membership_status=identity.membership_status,
            acl_version=identity.acl_version,
            permission_version=identity.permission_version,
        )

        # Create new refresh token
        refresh_token, _ = create_refresh_token(
            user_id=str(user.id),
            tenant_id=str(identity.tenant_id),
            family_id=str(new_family_id),
        )
        refresh_hash = hash_token(refresh_token)
        expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
        await refresh_repo.create(user.id, identity.tenant_id, refresh_hash, new_family_id, expires_at)

        # Audit log: token refresh
        await audit_log(
            db=db,
            tenant_id=identity.tenant_id,
            user_id=user.id,
            event_type="token.refresh",
            request_id=uuid4(),
            ip=None,
            metadata={"roles": identity.roles, "tenant_slug": identity.tenant_slug},
        )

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

        refresh_token = request.get("refresh_token")
        if not refresh_token:
            return {"detail": "Logged out"}

        payload = decode_token(refresh_token)
        if not payload:
            return {"detail": "Logged out"}

        token_hash = hash_token(refresh_token)
        refresh_repo = RefreshTokenRepository(db)
        stored_token = await refresh_repo.get_by_hash(token_hash)
        if stored_token:
            await refresh_repo.revoke_token(stored_token)

        # Audit log: user logout
        request_id = getattr(request_obj.state, "request_id", uuid4())
        client_ip = request_obj.client.host if request_obj.client else None
        tenant_id = UUID(payload.get("tenant_id", str(SYSTEM_TENANT_ID)))
        await audit_log(
            db=db,
            tenant_id=tenant_id,
            user_id=UUID(payload["sub"]),
            event_type="user.logout",
            request_id=request_id,
            ip=client_ip,
            metadata={},
        )

        return {"detail": "Logged out"}


    @router.post("/switch-tenant", response_model=TokenResponse)
    async def switch_tenant(
        request: SwitchTenantRequest,
        current_user: dict = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
    ) -> TokenResponse:
        tenant_repo = TenantRepository(db)
        member_repo = TenantMemberRepository(db)
        refresh_repo = RefreshTokenRepository(db)

        tenant = await tenant_repo.get_by_slug(request.tenant_slug)
        if not tenant:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tenant not found",
            )

        member = await member_repo.get_by_user_tenant(UUID(current_user["sub"]), tenant.id)
        if not member or member.status != MemberStatus.active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not a member of this tenant",
            )

        identity = await resolve_identity(db, UUID(current_user["sub"]), tenant.id)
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
        request: PasswordResetRequest,
        db: AsyncSession = Depends(get_db),
    ) -> dict:
        user_repo = UserRepository(db)
        reset_repo = PasswordResetTokenRepository(db)
        email_service = EmailService(get_email_provider(), settings.smtp_from)

        user = await user_repo.get_by_email(request.email)
        if not user:
            return {"detail": "If the email exists, a reset link has been sent"}

        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_token(raw_token)
        expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        await reset_repo.create(user.id, token_hash, expires_at)

        # Send raw token in email; frontend will POST it in body (not URL)
        reset_url = f"{settings.frontend_url}/auth/reset-password"
        await email_service.send_password_reset(user.email, reset_url, expires_at.isoformat(), raw_token)

        return {"detail": "If the email exists, a reset link has been sent"}


    @router.post("/password/reset", status_code=status.HTTP_202_ACCEPTED)
    @auth_rate_limit
    async def request_password_reset_alias(
        request: PasswordResetRequest,
        db: AsyncSession = Depends(get_db),
    ) -> dict:
        """Alias for /password/forgot for compatibility."""
        return await request_password_reset(request, db)


    @router.post("/password/reset", status_code=status.HTTP_200_OK)
    async def confirm_password_reset(
        request: PasswordResetConfirmRequest,
        db: AsyncSession = Depends(get_db),
    ) -> dict:
        user_repo = UserRepository(db)
        reset_repo = PasswordResetTokenRepository(db)

        token_hash = hash_token(request.token)
        reset_token = await reset_repo.get_by_hash(token_hash)
        if not reset_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired reset token",
            )

        if reset_token.expires_at < datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Reset token expired",
            )

        user = await user_repo.get_by_id(reset_token.user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found",
            )

        user.password_hash = hash_password(request.password)
        await reset_repo.mark_used(reset_token)
        await db.flush()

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

        user.password_hash = hash_password(request.new_password)
        await db.flush()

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