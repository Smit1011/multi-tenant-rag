from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from app.api.deps import get_current_superadmin, get_current_user
from app.api.v1 import platform as platform_routes
from app.api.v1 import tenants as tenant_routes
from app.models.tenant import Tenant, TenantStatus


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Override conftest.create_tables to avoid network DB connection for unit tests."""
    yield


@pytest.mark.asyncio
async def test_platform_list_tenants_success_for_superadmin():
    tenant_1 = MagicMock(spec=Tenant)
    tenant_1.id = uuid4()
    tenant_1.name = "Tenant 1"
    tenant_1.slug = "tenant-1"
    tenant_1.status = TenantStatus.active
    tenant_1.created_at = datetime.now(timezone.utc)

    tenant_2 = MagicMock(spec=Tenant)
    tenant_2.id = uuid4()
    tenant_2.name = "Tenant 2"
    tenant_2.slug = "tenant-2"
    tenant_2.status = TenantStatus.active
    tenant_2.created_at = datetime.now(timezone.utc)

    mock_db = AsyncMock()

    # Mock execute return values:
    # 1. select(Tenant)
    # 2. count(Tenant)
    # 3. count(TenantMember) for tenant 1
    # 4. count(Document) for tenant 1
    # 5. count(TenantMember) for tenant 2
    # 6. count(Document) for tenant 2
    tenants_result = MagicMock()
    tenants_result.scalars.return_value.all.return_value = [tenant_1, tenant_2]

    count_result = MagicMock()
    count_result.scalar_one.return_value = 2

    user_count_result = MagicMock()
    user_count_result.scalar_one.return_value = 5

    doc_count_result = MagicMock()
    doc_count_result.scalar_one.return_value = 12

    mock_db.execute.side_effect = [
        tenants_result,
        count_result,
        user_count_result,
        doc_count_result,
        user_count_result,
        doc_count_result,
    ]

    superadmin_identity = {
        "sub": str(uuid4()),
        "roles": ["superadmin"],
        "is_superadmin": True,
    }

    response = await platform_routes.list_tenants(
        skip=0,
        limit=50,
        status_filter="all",
        current_superadmin=superadmin_identity,
        db=mock_db,
    )

    assert response.total == 2
    assert len(response.tenants) == 2
    assert response.tenants[0].name == "Tenant 1"
    assert response.tenants[0].status == "active"
    assert response.tenants[0].user_count == 5
    assert response.tenants[0].document_count == 12


@pytest.mark.asyncio
async def test_get_current_tenant_returns_only_active_tenant():
    active_tenant_id = uuid4()

    mock_tenant = MagicMock(spec=Tenant)
    mock_tenant.id = active_tenant_id
    mock_tenant.name = "My Tenant"
    mock_tenant.slug = "my-tenant"
    mock_tenant.status = TenantStatus.active
    mock_tenant.created_at = datetime.now(timezone.utc)

    mock_db = AsyncMock()

    current_user = {
        "sub": str(uuid4()),
        "tenant_id": str(active_tenant_id),
        "roles": ["member"],
    }

    with patch("app.repositories.user.TenantRepository.get_by_id", return_value=mock_tenant):
        res = await tenant_routes.get_current_tenant(
            current_user=current_user,
            db=mock_db,
        )

    assert res["id"] == str(active_tenant_id)
    assert res["name"] == "My Tenant"
    assert res["slug"] == "my-tenant"
    assert res["status"] == "active"


@pytest.mark.asyncio
async def test_get_current_tenant_not_found():
    mock_db = AsyncMock()
    current_user = {
        "sub": str(uuid4()),
        "tenant_id": str(uuid4()),
        "roles": ["member"],
    }

    with patch("app.repositories.user.TenantRepository.get_by_id", return_value=None):
        with pytest.raises(HTTPException) as exc_info:
            await tenant_routes.get_current_tenant(
                current_user=current_user,
                db=mock_db,
            )
        assert exc_info.value.status_code == 404
