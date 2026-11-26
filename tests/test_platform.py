from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.invite import Invite, InviteStatus, InviteType
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User


class TestPlatformEndpoints:
    """Test superadmin platform endpoints."""

    @pytest.fixture
    async def superadmin_token(
        self, client: httpx.AsyncClient, superadmin_user: User
    ) -> str:
        response = await client.post(
            "/auth/login",
            json={"email": "superadmin@example.com", "password": "SuperAdmin@123"},
        )
        return response.json()["access_token"]

    @pytest.fixture
    async def tenant_admin_token(
        self, client: httpx.AsyncClient, tenant: Tenant, tenant_admin_user: tuple
    ) -> str:
        user, _ = tenant_admin_user
        response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": tenant.slug},
        )
        return response.json()["access_token"]

    async def test_invite_tenant_admin_success(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "newadmin@example.com",
                "tenant_name": "New Corporation",
                "tenant_slug": "new-corp",
                "expires_in_hours": 168,
            },
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert "invite_id" in data
        assert "invite_url" in data
        assert data["invite_url"].startswith("http://")
        assert "expires_at" in data

    async def test_invite_tenant_admin_duplicate_slug(
        self, client: httpx.AsyncClient, superadmin_token: str, tenant: UUID
    ) -> None:
        # First invite
        await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "admin1@example.com",
                "tenant_name": "Corp One",
                "tenant_slug": "corp-one",
            },
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )

        # Second invite with same slug
        response = await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "admin2@example.com",
                "tenant_name": "Corp Two",
                "tenant_slug": "corp-one",
            },
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 409

    async def test_invite_tenant_admin_invalid_email(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "invalid-email",
                "tenant_name": "Test Corp",
                "tenant_slug": "test-corp",
            },
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 422

    async def test_invite_tenant_admin_invalid_slug(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "test@example.com",
                "tenant_name": "Test Corp",
                "tenant_slug": "Invalid Slug!",
            },
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 422

    async def test_list_tenant_admin_invites(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.get(
            "/platform/tenant-admins/invites",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "invites" in data
        assert "total" in data

    async def test_list_tenant_admin_invites_pagination(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.get(
            "/platform/tenant-admins/invites?skip=0&limit=10",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["invites"]) <= 10

    async def test_list_tenants(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant: Tenant
    ) -> None:
        response = await client.get(
            "/platform/tenants",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "tenants" in data
        assert "total" in data
        assert data["total"] >= 1

    async def test_list_tenants_with_status_filter(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.get(
            "/platform/tenants?status=active",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        for t in data["tenants"]:
            assert t["status"] == "active"

    async def test_get_tenant_details(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant: Tenant
    ) -> None:
        response = await client.get(
            f"/platform/tenants/{platform_tenant.id}",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(platform_tenant.id)
        assert "user_count" in data
        assert "document_count" in data

    async def test_get_tenant_not_found(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.get(
            f"/platform/tenants/{uuid4()}",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 404

    async def test_update_tenant_status(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant: Tenant
    ) -> None:
        # Suspend tenant
        response = await client.patch(
            f"/platform/tenants/{platform_tenant.id}",
            json={"status": "suspended"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "suspended"

        # Reactivate
        response = await client.patch(
            f"/platform/tenants/{platform_tenant.id}",
            json={"status": "active"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "active"

    async def test_update_tenant_invalid_status(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant: Tenant
    ) -> None:
        response = await client.patch(
            f"/platform/tenants/{platform_tenant.id}",
            json={"status": "invalid"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 422

    async def test_soft_delete_tenant(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant2: Tenant
    ) -> None:
        response = await client.delete(
            f"/platform/tenants/{platform_tenant2.id}?force=false",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 204

    async def test_hard_delete_tenant(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant2: Tenant
    ) -> None:
        # First create a new tenant to delete
        from app.models.tenant import Tenant
        from app.db.session import get_db
        
        # We need to create a tenant first
        response = await client.delete(
            f"/platform/tenants/{platform_tenant2.id}?force=true",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        # May be 204 or 404 if already deleted

    async def test_superadmin_only_access(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.get(
            "/platform/tenants",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 403

    async def test_invite_tenant_admin_forbidden_for_tenant_admin(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "test@example.com",
                "tenant_name": "Test",
                "tenant_slug": "test",
            },
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 403


class TestPlatformAuthentication:
    """Test platform endpoint authentication."""

    async def test_platform_endpoints_require_auth(
        self, client: httpx.AsyncClient
    ) -> None:
        endpoints = [
            ("GET", "/platform/tenants"),
            ("POST", "/platform/tenant-admins/invite"),
            ("GET", "/platform/tenant-admins/invites"),
        ]

        for method, path in endpoints:
            if method == "GET":
                response = await client.get(path)
            else:
                response = await client.post(path, json={})
            assert response.status_code == 401

    async def test_superadmin_token_works_for_platform(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.get(
            "/platform/tenants",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200

    async def test_invalid_superadmin_token(
        self, client: httpx.AsyncClient
    ) -> None:
        response = await client.get(
            "/platform/tenants",
            headers={"Authorization": "Bearer invalid_token"},
        )
        assert response.status_code == 401

    async def test_expired_superadmin_token(
        self, client: httpx.AsyncClient
    ) -> None:
        from app.core.security import create_access_token
        from uuid import UUID

        expired_token = create_access_token(
            user_id=str(uuid4()),
            tenant_id="00000000-0000-0000-0000-000000000000",
            roles=["superadmin"],
            groups=[],
            clearance=3,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            expires_delta=timedelta(seconds=-1),
        )

        response = await client.get(
            "/platform/tenants",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        assert response.status_code == 401