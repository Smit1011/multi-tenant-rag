from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api import deps
from app.core.security import create_access_token


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables to avoid network DB connection for unit tests."""
    yield


@pytest.mark.asyncio
async def test_get_current_user_superadmin_verified_in_db():
    user_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(deps.SYSTEM_TENANT_ID),
        roles=["superadmin"],
        groups=[],
        clearance=3,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    # Case 1: User is active superadmin in DB
    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.email = "admin@example.com"
    mock_user.full_name = "Admin User"
    mock_user.is_active = True
    mock_user.is_superadmin = True
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    user_dict = await deps.get_current_user(
        authorization=f"Bearer {token}",
        db=mock_db,
    )
    assert user_dict["sub"] == str(user_id)
    assert user_dict["email"] == "admin@example.com"
    assert user_dict["roles"] == ["superadmin"]


@pytest.mark.asyncio
async def test_get_current_user_superadmin_rejected_if_not_superadmin_in_db():
    user_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(deps.SYSTEM_TENANT_ID),
        roles=["superadmin"],
        groups=[],
        clearance=3,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    # User in DB is NOT superadmin
    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.is_active = True
    mock_user.is_superadmin = False
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    with pytest.raises(HTTPException) as exc_info:
        await deps.get_current_user(
            authorization=f"Bearer {token}",
            db=mock_db,
        )
    assert exc_info.value.status_code == 403
    assert "Superadmin access required" in exc_info.value.detail


@pytest.mark.asyncio
async def test_get_current_user_superadmin_rejected_if_inactive_or_deleted():
    user_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(deps.SYSTEM_TENANT_ID),
        roles=["superadmin"],
        groups=[],
        clearance=3,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    # User in DB is inactive
    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.is_active = False
    mock_user.is_superadmin = True
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    with pytest.raises(HTTPException) as exc_info:
        await deps.get_current_user(
            authorization=f"Bearer {token}",
            db=mock_db,
        )
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_get_current_user_malformed_token_payload():
    mock_db = AsyncMock()
    with patch("app.api.deps.decode_token", return_value={"type": "access", "sub": "invalid-uuid", "tenant_id": "bad"}):
        with pytest.raises(HTTPException) as exc_info:
            await deps.get_current_user(
                authorization="Bearer valid.looking.token",
                db=mock_db,
            )
        assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_get_current_user_optional_no_header():
    mock_db = AsyncMock()
    result = await deps.get_current_user_optional(authorization=None, db=mock_db)
    assert result is None


@pytest.mark.asyncio
async def test_get_current_user_optional_invalid_header():
    mock_db = AsyncMock()
    # Not Bearer
    assert await deps.get_current_user_optional(authorization="Basic 12345", db=mock_db) is None
    # Empty Bearer token
    assert await deps.get_current_user_optional(authorization="Bearer ", db=mock_db) is None
    assert await deps.get_current_user_optional(authorization="Bearer", db=mock_db) is None


@pytest.mark.asyncio
async def test_get_current_user_optional_invalid_or_expired_token():
    mock_db = AsyncMock()
    assert await deps.get_current_user_optional(authorization="Bearer invalid.jwt.token", db=mock_db) is None


@pytest.mark.asyncio
async def test_get_current_user_optional_malformed_claims():
    mock_db = AsyncMock()
    with patch("app.api.deps.decode_token", return_value={"type": "access", "sub": "invalid-uuid", "tenant_id": "bad"}):
        result = await deps.get_current_user_optional(
            authorization="Bearer valid.looking.token",
            db=mock_db,
        )
        assert result is None


@pytest.mark.asyncio
async def test_get_current_user_optional_superadmin_verified_in_db():
    user_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(deps.SYSTEM_TENANT_ID),
        roles=["superadmin"],
        groups=[],
        clearance=3,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.email = "admin@example.com"
    mock_user.is_active = True
    mock_user.is_superadmin = True
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    result = await deps.get_current_user_optional(
        authorization=f"Bearer {token}",
        db=mock_db,
    )
    assert result is not None
    assert result["sub"] == str(user_id)
    assert result["roles"] == ["superadmin"]


@pytest.mark.asyncio
async def test_get_current_user_optional_superadmin_rejected_if_not_superadmin():
    user_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(deps.SYSTEM_TENANT_ID),
        roles=["superadmin"],
        groups=[],
        clearance=3,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    # User in DB is NOT superadmin
    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.is_active = True
    mock_user.is_superadmin = False
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    result = await deps.get_current_user_optional(
        authorization=f"Bearer {token}",
        db=mock_db,
    )
    # Must cleanly return None instead of raising an exception
    assert result is None


@pytest.mark.asyncio
async def test_get_current_user_optional_superadmin_rejected_if_inactive():
    user_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(deps.SYSTEM_TENANT_ID),
        roles=["superadmin"],
        groups=[],
        clearance=3,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction.return_value = True

    # User in DB is inactive
    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.is_active = False
    mock_user.is_superadmin = True
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    result = await deps.get_current_user_optional(
        authorization=f"Bearer {token}",
        db=mock_db,
    )
    # Must cleanly return None
    assert result is None


@pytest.mark.asyncio
async def test_get_current_user_optional_tenant_user_success():
    user_id = uuid4()
    tenant_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=["member"],
        groups=["eng"],
        clearance=2,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_identity = MagicMock()
    mock_identity.user_id = user_id
    mock_identity.tenant_id = tenant_id
    mock_identity.tenant_slug = "acme"
    mock_identity.roles = ["member"]
    mock_identity.groups = ["eng"]
    mock_identity.clearance = 2
    mock_identity.membership_status = "active"
    mock_identity.acl_version = 1
    mock_identity.permission_version = 1

    with patch("app.api.deps.set_tenant_context", new_callable=AsyncMock) as mock_set_tenant:
        with patch("app.api.deps.resolve_identity", return_value=mock_identity) as mock_resolve:
            result = await deps.get_current_user_optional(
                authorization=f"Bearer {token}",
                db=mock_db,
            )
            assert result is not None
            assert result["sub"] == str(user_id)
            assert result["tenant_id"] == str(tenant_id)
            assert result["tenant_slug"] == "acme"
            mock_set_tenant.assert_awaited_once_with(mock_db, tenant_id)
            mock_resolve.assert_awaited_once_with(mock_db, user_id, tenant_id)


@pytest.mark.asyncio
async def test_get_current_user_optional_tenant_user_identity_not_found():
    user_id = uuid4()
    tenant_id = uuid4()
    token, _ = create_access_token(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=["member"],
        groups=[],
        clearance=1,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    with patch("app.api.deps.set_tenant_context", new_callable=AsyncMock):
        with patch("app.api.deps.resolve_identity", return_value=None):
            result = await deps.get_current_user_optional(
                authorization=f"Bearer {token}",
                db=mock_db,
            )
            assert result is None

