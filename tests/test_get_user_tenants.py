from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.models.tenant import MemberRole, MemberStatus, TenantStatus
from app.services.identity import get_user_tenants


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables to avoid network DB connection for unit tests."""
    yield


@pytest.mark.asyncio
async def test_get_user_tenants_with_platform_session_factory():
    user_id = uuid4()
    tenant_1_id = uuid4()
    tenant_2_id = uuid4()

    # Member 1
    mock_member_1 = MagicMock()
    mock_member_1.tenant_id = tenant_1_id
    mock_member_1.role = MemberRole.owner
    mock_member_1.clearance = 3
    mock_member_1.status = MemberStatus.active
    mock_member_1.joined_at = datetime.now(timezone.utc)

    mock_tenant_1 = MagicMock()
    mock_tenant_1.id = tenant_1_id
    mock_tenant_1.name = "Tenant Alpha"
    mock_tenant_1.slug = "alpha"

    # Member 2
    mock_member_2 = MagicMock()
    mock_member_2.tenant_id = tenant_2_id
    mock_member_2.role = MemberRole.member
    mock_member_2.clearance = 1
    mock_member_2.status = MemberStatus.active
    mock_member_2.joined_at = datetime.now(timezone.utc)

    mock_tenant_2 = MagicMock()
    mock_tenant_2.id = tenant_2_id
    mock_tenant_2.name = "Tenant Beta"
    mock_tenant_2.slug = "beta"

    # Mock platform session
    mock_platform_session = AsyncMock()
    result_mock = MagicMock()
    result_mock.all.return_value = [
        (mock_member_1, mock_tenant_1),
        (mock_member_2, mock_tenant_2),
    ]
    mock_platform_session.execute.return_value = result_mock

    # Session context manager mock
    session_ctx = AsyncMock()
    session_ctx.__aenter__.return_value = mock_platform_session
    session_ctx.__aexit__.return_value = None

    mock_platform_factory = MagicMock(return_value=session_ctx)

    mock_db = AsyncMock()

    with patch("app.db.session.platform_session_factory", mock_platform_factory):
        memberships = await get_user_tenants(mock_db, user_id)

    assert len(memberships) == 2
    assert memberships[0]["tenant_id"] == str(tenant_1_id)
    assert memberships[0]["tenant_slug"] == "alpha"
    assert memberships[0]["role"] == "owner"
    assert memberships[0]["status"] == "active"
    assert memberships[0]["clearance"] == 3

    assert memberships[1]["tenant_id"] == str(tenant_2_id)
    assert memberships[1]["tenant_slug"] == "beta"
    assert memberships[1]["role"] == "member"
    assert memberships[1]["status"] == "active"
    assert memberships[1]["clearance"] == 1

    # Verify platform session was used instead of db
    mock_platform_session.execute.assert_awaited_once()
    mock_db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_user_tenants_fallback_to_db():
    user_id = uuid4()
    tenant_id = uuid4()

    mock_member = MagicMock()
    mock_member.tenant_id = tenant_id
    mock_member.role = MemberRole.admin
    mock_member.clearance = 2
    mock_member.status = MemberStatus.active
    mock_member.joined_at = datetime.now(timezone.utc)

    mock_tenant = MagicMock()
    mock_tenant.id = tenant_id
    mock_tenant.name = "Fallback Tenant"
    mock_tenant.slug = "fallback"

    mock_db = AsyncMock()
    result_mock = MagicMock()
    result_mock.all.return_value = [(mock_member, mock_tenant)]
    mock_db.execute.return_value = result_mock

    with patch("app.db.session.platform_session_factory", None):
        memberships = await get_user_tenants(mock_db, user_id)

    assert len(memberships) == 1
    assert memberships[0]["tenant_id"] == str(tenant_id)
    assert memberships[0]["tenant_slug"] == "fallback"
    assert memberships[0]["role"] == "admin"
    assert memberships[0]["status"] == "active"

    mock_db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_user_tenants_returns_empty_when_no_memberships():
    user_id = uuid4()
    mock_db = AsyncMock()
    result_mock = MagicMock()
    result_mock.all.return_value = []
    mock_db.execute.return_value = result_mock

    with patch("app.db.session.platform_session_factory", None):
        memberships = await get_user_tenants(mock_db, user_id)

    assert memberships == []
