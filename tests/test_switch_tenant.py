from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.v1.auth import switch_tenant
from app.models.tenant import MemberRole, MemberStatus
from app.schemas.auth import SwitchTenantRequest
from app.services.identity import IdentityContext


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables to avoid network DB connection for unit tests."""
    yield


@pytest.mark.asyncio
async def test_switch_tenant_success():
    user_id = uuid4()
    tenant_a_id = uuid4()
    tenant_b_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    current_user = {
        "sub": str(user_id),
        "tenant_id": str(tenant_a_id),
        "roles": ["member"],
    }

    mock_memberships = [
        {
            "tenant_id": str(tenant_a_id),
            "tenant_name": "Tenant A",
            "tenant_slug": "tenant-a",
            "role": "member",
            "clearance": 1,
            "status": "active",
        },
        {
            "tenant_id": str(tenant_b_id),
            "tenant_name": "Tenant B",
            "tenant_slug": "tenant-b",
            "role": "admin",
            "clearance": 2,
            "status": "active",
        },
    ]

    mock_identity_b = IdentityContext(
        user_id=user_id,
        tenant_id=tenant_b_id,
        tenant_slug="tenant-b",
        tenant_name="Tenant B",
        email="user@example.com",
        full_name="Test User",
        roles=["admin"],
        groups=["eng"],
        clearance=2,
        membership_status="active",
        acl_version=1,
        permission_version=1,
        is_active=True,
    )

    request = SwitchTenantRequest(tenant_slug="tenant-b")

    with patch("app.api.v1.auth.get_user_tenants", return_value=mock_memberships) as mock_get_tenants:
        with patch("app.db.session.set_tenant_context", new_callable=AsyncMock) as mock_set_context:
            with patch("app.api.v1.auth.resolve_identity", return_value=mock_identity_b) as mock_resolve:
                with patch("app.repositories.user.RefreshTokenRepository.create", new_callable=AsyncMock) as mock_create_rt:
                    res = await switch_tenant(
                        request=request,
                        current_user=current_user,
                        db=mock_db,
                    )

    assert res.access_token is not None
    assert res.refresh_token is not None
    mock_get_tenants.assert_awaited_once_with(mock_db, user_id)
    mock_set_context.assert_awaited_once_with(mock_db, tenant_b_id)
    mock_resolve.assert_awaited_once_with(mock_db, user_id, tenant_b_id)
    mock_create_rt.assert_awaited_once()


@pytest.mark.asyncio
async def test_switch_tenant_revokes_old_refresh_token():
    user_id = uuid4()
    tenant_a_id = uuid4()
    tenant_b_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    current_user = {
        "sub": str(user_id),
        "tenant_id": str(tenant_a_id),
        "roles": ["member"],
    }

    mock_memberships = [
        {
            "tenant_id": str(tenant_b_id),
            "tenant_name": "Tenant B",
            "tenant_slug": "tenant-b",
            "role": "admin",
            "clearance": 2,
            "status": "active",
        },
    ]

    mock_identity_b = IdentityContext(
        user_id=user_id,
        tenant_id=tenant_b_id,
        tenant_slug="tenant-b",
        tenant_name="Tenant B",
        email="user@example.com",
        full_name="Test User",
        roles=["admin"],
        groups=[],
        clearance=2,
        membership_status="active",
        acl_version=1,
        permission_version=1,
        is_active=True,
    )

    mock_old_token = MagicMock()
    mock_old_token.revoked_at = None

    request = SwitchTenantRequest(tenant_slug="tenant-b", refresh_token="old_raw_refresh_token")

    with patch("app.api.v1.auth.get_user_tenants", return_value=mock_memberships):
        with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
            with patch("app.api.v1.auth.resolve_identity", return_value=mock_identity_b):
                with patch("app.repositories.user.RefreshTokenRepository.get_by_hash", return_value=mock_old_token):
                    with patch("app.repositories.user.RefreshTokenRepository.create", new_callable=AsyncMock):
                        await switch_tenant(
                            request=request,
                            current_user=current_user,
                            db=mock_db,
                        )

    assert mock_old_token.revoked_at is not None
    mock_db.flush.assert_awaited()


@pytest.mark.asyncio
async def test_switch_tenant_rejected_if_not_member_of_target():
    user_id = uuid4()
    tenant_a_id = uuid4()

    mock_db = AsyncMock()

    current_user = {
        "sub": str(user_id),
        "tenant_id": str(tenant_a_id),
        "roles": ["member"],
    }

    mock_memberships = [
        {
            "tenant_id": str(tenant_a_id),
            "tenant_name": "Tenant A",
            "tenant_slug": "tenant-a",
            "role": "member",
            "clearance": 1,
            "status": "active",
        },
    ]

    request = SwitchTenantRequest(tenant_slug="foreign-tenant")

    with patch("app.api.v1.auth.get_user_tenants", return_value=mock_memberships):
        with pytest.raises(HTTPException) as exc_info:
            await switch_tenant(
                request=request,
                current_user=current_user,
                db=mock_db,
            )
        assert exc_info.value.status_code == 403
        assert "Not a member" in exc_info.value.detail
