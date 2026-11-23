from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.models.tenant import MemberRole, MemberStatus, TenantStatus
from app.services.identity import IdentityContext, resolve_identity


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables to avoid network DB connection for unit tests."""
    yield


@pytest.mark.asyncio
async def test_resolve_identity_success():
    user_id = uuid4()
    tenant_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    # Active user
    mock_user = MagicMock()
    mock_user.id = user_id
    mock_user.email = "alice@example.com"
    mock_user.full_name = "Alice Smith"
    mock_user.is_active = True
    mock_user.deleted_at = None

    # Active member
    mock_member = MagicMock()
    mock_member.user_id = user_id
    mock_member.tenant_id = tenant_id
    mock_member.role = MemberRole.admin
    mock_member.status = MemberStatus.active
    mock_member.clearance = 2
    mock_member.deleted_at = None

    # Active tenant
    mock_tenant = MagicMock()
    mock_tenant.id = tenant_id
    mock_tenant.name = "Acme Corp"
    mock_tenant.slug = "acme"
    mock_tenant.status = TenantStatus.active
    mock_tenant.deleted_at = None

    # Mock db.get: returns user on first call, tenant on second call
    def mock_get(model, pk):
        if pk == user_id:
            return mock_user
        if pk == tenant_id:
            return mock_tenant
        return None

    mock_db.get.side_effect = mock_get

    # Mock db.execute: returns membership on first call, groups on second call
    member_result = MagicMock()
    member_result.scalar_one_or_none.return_value = mock_member

    groups_result = MagicMock()
    groups_result.all.return_value = [("engineering",), ("security",)]

    mock_db.execute.side_effect = [member_result, groups_result]

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock) as mock_set_tenant:
        identity = await resolve_identity(mock_db, user_id, tenant_id)

        assert identity is not None
        assert isinstance(identity, IdentityContext)
        assert identity.user_id == user_id
        assert identity.tenant_id == tenant_id
        assert identity.tenant_slug == "acme"
        assert identity.tenant_name == "Acme Corp"
        assert identity.email == "alice@example.com"
        assert identity.roles == ["admin"]
        assert identity.groups == ["engineering", "security"]
        assert identity.clearance == 2
        assert identity.membership_status == "active"
        assert identity.is_active is True

        mock_set_tenant.assert_awaited_once_with(mock_db, tenant_id)


@pytest.mark.asyncio
async def test_resolve_identity_user_inactive_or_deleted():
    user_id = uuid4()
    tenant_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    # Inactive user
    mock_user = MagicMock()
    mock_user.is_active = False
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None

    # Soft-deleted user
    mock_user.is_active = True
    mock_user.deleted_at = datetime.now(timezone.utc)
    mock_db.get.return_value = mock_user

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None


@pytest.mark.asyncio
async def test_resolve_identity_user_not_found():
    user_id = uuid4()
    tenant_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)
    mock_db.get.return_value = None

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None


@pytest.mark.asyncio
async def test_resolve_identity_member_inactive_or_deleted():
    user_id = uuid4()
    tenant_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_user = MagicMock()
    mock_user.is_active = True
    mock_user.deleted_at = None
    mock_db.get.return_value = mock_user

    # Inactive membership
    mock_member = MagicMock()
    mock_member.status = MemberStatus.inactive
    mock_member.deleted_at = None
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = mock_member
    mock_db.execute.return_value = exec_result

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None

    # Soft-deleted membership
    mock_member.status = MemberStatus.active
    mock_member.deleted_at = datetime.now(timezone.utc)
    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None

    # No membership
    exec_result.scalar_one_or_none.return_value = None
    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None


@pytest.mark.asyncio
async def test_resolve_identity_tenant_suspended_deleted_or_not_found():
    user_id = uuid4()
    tenant_id = uuid4()

    mock_db = AsyncMock()
    mock_db.in_transaction = MagicMock(return_value=True)

    mock_user = MagicMock()
    mock_user.is_active = True
    mock_user.deleted_at = None

    mock_member = MagicMock()
    mock_member.status = MemberStatus.active
    mock_member.deleted_at = None
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = mock_member
    mock_db.execute.return_value = exec_result

    # Suspended tenant
    mock_tenant = MagicMock()
    mock_tenant.status = TenantStatus.suspended
    mock_tenant.deleted_at = None

    def mock_get(model, pk):
        if pk == user_id:
            return mock_user
        if pk == tenant_id:
            return mock_tenant
        return None

    mock_db.get.side_effect = mock_get

    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None

    # Soft-deleted tenant
    mock_tenant.status = TenantStatus.active
    mock_tenant.deleted_at = datetime.now(timezone.utc)
    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None

    # Tenant not found
    mock_tenant = None
    with patch("app.db.session.set_tenant_context", new_callable=AsyncMock):
        assert await resolve_identity(mock_db, user_id, tenant_id) is None
