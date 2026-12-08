from __future__ import annotations

from typing import AsyncGenerator
from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import decode_token, verify_token_type, is_token_expired
from app.db.session import get_db as get_db_session, get_platform_db as get_platform_db_session, set_tenant_context
from app.services.identity import resolve_identity

settings = get_settings()
SYSTEM_TENANT_ID = UUID("00000000-0000-0000-0000-000000000000")


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async for session in get_db_session():
        yield session


async def get_current_user(
    authorization: str = Header(None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
        )

    parts = authorization.split(" ", 1)
    if len(parts) != 2 or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
        )

    token = parts[1].strip()
    payload = decode_token(token)

    if not payload or not verify_token_type(payload, "access") or is_token_expired(payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    try:
        user_id = UUID(str(payload["sub"]))
        tenant_id_str = str(payload["tenant_id"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload claims",
        )

    # Handle superadmin with system tenant ID - must verify superadmin status in database
    if tenant_id_str == str(SYSTEM_TENANT_ID):
        from app.models.user import User
        user = await db.get(User, user_id)
        if not user or not user.is_active or not user.is_superadmin or user.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Superadmin access required or account inactive",
            )
        return {
            "sub": str(user.id),
            "email": user.email,
            "tenant_id": str(SYSTEM_TENANT_ID),
            "tenant_slug": "system",
            "roles": ["superadmin"],
            "groups": [],
            "clearance": 3,
            "membership_status": "active",
            "acl_version": 1,
            "permission_version": 1,
        }

    try:
        tenant_id = UUID(tenant_id_str)
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid tenant ID in token",
        )

    # Set transaction-local tenant context for RLS before tenant-protected queries
    if not db.in_transaction():
        await db.begin()
    await set_tenant_context(db, tenant_id)

    identity = await resolve_identity(db, user_id, tenant_id)
    if not identity:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Identity not found or inactive",
        )

    return {
        "sub": str(identity.user_id),
        "tenant_id": str(identity.tenant_id),
        "tenant_slug": identity.tenant_slug,
        "roles": identity.roles,
        "groups": identity.groups,
        "clearance": identity.clearance,
        "membership_status": identity.membership_status,
        "acl_version": identity.acl_version,
        "permission_version": identity.permission_version,
    }


async def get_current_user_optional(
    authorization: str = Header(None),
    db: AsyncSession = Depends(get_db),
) -> dict | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None

    parts = authorization.split(" ", 1)
    if len(parts) != 2 or not parts[1].strip():
        return None

    token = parts[1].strip()
    payload = decode_token(token)

    if not payload or not verify_token_type(payload, "access") or is_token_expired(payload):
        return None

    try:
        user_id = UUID(str(payload["sub"]))
        tenant_id_str = str(payload["tenant_id"])
    except (KeyError, ValueError, TypeError):
        return None

    # Handle superadmin with system tenant ID - must verify superadmin status in database
    if tenant_id_str == str(SYSTEM_TENANT_ID):
        from app.models.user import User
        user = await db.get(User, user_id)
        if not user or not user.is_active or not user.is_superadmin or user.deleted_at is not None:
            return None
        return {
            "sub": str(user.id),
            "email": user.email,
            "tenant_id": str(SYSTEM_TENANT_ID),
            "tenant_slug": "system",
            "roles": ["superadmin"],
            "groups": [],
            "clearance": 3,
            "membership_status": "active",
            "acl_version": 1,
            "permission_version": 1,
        }

    try:
        tenant_id = UUID(tenant_id_str)
    except (ValueError, TypeError):
        return None

    # Set transaction-local tenant context for RLS before tenant-protected queries
    if not db.in_transaction():
        await db.begin()
    await set_tenant_context(db, tenant_id)

    identity = await resolve_identity(db, user_id, tenant_id)
    if not identity:
        return None

    return {
        "sub": str(identity.user_id),
        "tenant_id": str(identity.tenant_id),
        "tenant_slug": identity.tenant_slug,
        "roles": identity.roles,
        "groups": identity.groups,
        "clearance": identity.clearance,
        "membership_status": identity.membership_status,
        "acl_version": identity.acl_version,
        "permission_version": identity.permission_version,
    }


async def get_current_superadmin(
    authorization: str = Header(None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get current user and verify they are a platform superadmin."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
        )

    parts = authorization.split(" ", 1)
    if len(parts) != 2 or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
        )

    token = parts[1].strip()
    payload = decode_token(token)

    if not payload or not verify_token_type(payload, "access") or is_token_expired(payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    user_id = UUID(payload["sub"])

    # For superadmin, check is_superadmin directly
    from app.models.user import User
    user = await db.get(User, user_id)
    if not user or not user.is_active or not user.is_superadmin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superadmin access required",
        )

    return {
        "sub": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "is_superadmin": True,
    }


async def get_platform_db(
    superadmin: dict = Depends(get_current_superadmin),
) -> AsyncGenerator[AsyncSession, None]:
    """Dependency providing a dedicated platform database session (rag_platform role).
    
    Guarded by get_current_superadmin: ordinary users and unauthenticated callers
    can NEVER acquire a platform database connection.
    """
    async for session in get_platform_db_session():
        yield session