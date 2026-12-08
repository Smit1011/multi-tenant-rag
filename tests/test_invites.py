from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_token, generate_token_hash
from app.models.invite import Invite, InviteStatus, InviteType
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.models.group import Group, GroupMember


class TestInviteEndpoints:
    """Test invite endpoints."""

    @pytest.fixture
    async def tenant_admin_token(
        self, client: httpx.AsyncClient, tenant: Tenant, tenant_admin_user: tuple[User, TenantMember]
    ) -> str:
        user, _ = tenant_admin_user
        response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": tenant.slug},
        )
        return response.json()["access_token"]

    @pytest.fixture
    async def superadmin_token(
        self, client: httpx.AsyncClient, superadmin_user: User
    ) -> str:
        response = await client.post(
            "/auth/login",
            json={"email": "superadmin@example.com", "password": "SuperAdmin@123"},
        )
        return response.json()["access_token"]

    async def test_create_invite_success(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant
    ) -> None:
        response = await client.post(
            f"/tenants/{tenant.id}/invites",
            json={
                "email": "newuser@example.com",
                "role": "member",
                "max_uses": 1,
                "expires_in_hours": 72,
            },
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["email"] == "newuser@example.com"
        assert data["role"] == "member"
        assert data["max_uses"] == 1
        assert data["status"] == "pending"

    async def test_create_invite_without_email(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant
    ) -> None:
        response = await client.post(
            f"/tenants/{tenant.id}/invites",
            json={
                "role": "admin",
                "max_uses": 5,
                "expires_in_hours": 168,
            },
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["email"] is None
        assert data["role"] == "admin"
        assert data["max_uses"] == 5

    async def test_create_invite_with_group(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant, db: AsyncSession
    ) -> None:
        group = Group(
            id=uuid4(),
            tenant_id=tenant.id,
            name="Developers",
        )
        db.add(group)
        await db.commit()
        await db.refresh(group)

        response = await client.post(
            f"/tenants/{tenant.id}/invites",
            json={
                "email": "dev@example.com",
                "role": "member",
                "group_id": str(group.id),
                "max_uses": 1,
            },
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["group_id"] == str(group.id)

    async def test_create_invite_forbidden_for_member(
        self, client: httpx.AsyncClient, regular_user: tuple[User, TenantMember], tenant: Tenant
    ) -> None:
        user, _ = regular_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "user@example.com", "password": "UserPass@123", "tenant_slug": tenant.slug},
        )
        token = login_response.json()["access_token"]

        response = await client.post(
            f"/tenants/{tenant.id}/invites",
            json={"email": "new@example.com", "role": "member"},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 403

    async def test_create_invite_forbidden_for_other_tenant(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant2: Tenant
    ) -> None:
        response = await client.post(
            f"/tenants/{tenant2.id}/invites",
            json={"email": "new@example.com", "role": "member"},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 403

    async def test_create_invite_duplicate_slug(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant
    ) -> None:
        # Create first invite
        await client.post(
            f"/tenants/{tenant.id}/invites",
            json={"email": "user1@example.com", "role": "member"},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        # Try to create another with same email (if unique constraint)
        response = await client.post(
            f"/tenants/{tenant.id}/invites",
            json={"email": "user1@example.com", "role": "admin"},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        # Should succeed since no unique constraint on email per tenant

    async def test_list_invites_success(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant
    ) -> None:
        # Create a few invites
        for i in range(3):
            await client.post(
                f"/tenants/{tenant.id}/invites",
                json={"email": f"user{i}@example.com", "role": "member"},
                headers={"Authorization": f"Bearer {tenant_admin_token}"},
            )

        response = await client.get(
            f"/tenants/{tenant.id}/invites",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] >= 3
        assert len(data["invites"]) >= 3

    async def test_list_invites_pagination(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant
    ) -> None:
        for i in range(5):
            await client.post(
                f"/tenants/{tenant.id}/invites",
                json={"email": f"user{i}@example.com", "role": "member"},
                headers={"Authorization": f"Bearer {tenant_admin_token}"},
            )

        response = await client.get(
            f"/tenants/{tenant.id}/invites?skip=0&limit=2",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["invites"]) == 2

    async def test_revoke_invite_success(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant
    ) -> None:
        create_response = await client.post(
            f"/tenants/{tenant.id}/invites",
            json={"email": "revoke@example.com", "role": "member"},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        invite_id = create_response.json()["id"]

        response = await client.delete(
            f"/tenants/{tenant.id}/invites/{invite_id}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 204

        # Verify revoked
        list_response = await client.get(
            f"/tenants/{tenant.id}/invites",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        revoked = [i for i in list_response.json()["invites"] if i["id"] == invite_id]
        assert len(revoked) == 1
        assert revoked[0]["status"] == "revoked"

    async def test_revoke_invite_not_found(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant
    ) -> None:
        response = await client.delete(
            f"/tenants/{tenant.id}/invites/{uuid4()}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 404

    async def test_preview_invite_success(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant.id,
            email="preview@example.com",
            role="member",
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=72),
            max_uses=1,
            used_count=0,
            status=InviteStatus.pending.value,
            created_by=user.id,
        )
        db.add(invite)
        await db.commit()
        await db.refresh(invite)

        response = await client.get(f"/tenants/auth/invites/{raw_token}")

        assert response.status_code == 200
        data = response.json()
        assert data["tenant_name"] == tenant.name
        assert data["tenant_slug"] == tenant.slug
        assert data["role"] == "member"

    async def test_preview_invite_expired(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        # Set created_at to 2 hours ago, expires_at to 1 hour ago
        created_at = datetime.now(timezone.utc) - timedelta(hours=2)
        expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant.id,
            email="expired@example.com",
            role="member",
            token_hash=token_hash,
            expires_at=expires_at,
            max_uses=1,
            used_count=0,
            status=InviteStatus.pending.value,
            created_by=user.id,
            created_at=created_at,
        )
        db.add(invite)
        await db.commit()

        response = await client.get(f"/tenants/auth/invites/{raw_token}")
        assert response.status_code == 410

    async def test_preview_invite_revoked(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant.id,
            email="revoked@example.com",
            role="member",
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=72),
            max_uses=1,
            used_count=0,
            status=InviteStatus.revoked.value,
            revoked_at=datetime.now(timezone.utc),
            created_by=user.id,
        )
        db.add(invite)
        await db.commit()

        response = await client.get(f"/tenants/auth/invites/{raw_token}")
        assert response.status_code == 410

    async def test_preview_invite_used_up(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant.id,
            email="used@example.com",
            role="member",
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=72),
            max_uses=1,
            used_count=1,
            status=InviteStatus.pending.value,
            created_by=user.id,
        )
        db.add(invite)
        await db.commit()

        response = await client.get(f"/tenants/auth/invites/{raw_token}")

        response = await client.get(f"/tenants/auth/invites/{raw_token}")
        assert response.status_code == 410

    async def test_preview_invite_tenant_admin_type(
        self, client: httpx.AsyncClient, tenant: Tenant, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        invite = Invite(
            id=uuid4(),
            tenant_id=None,
            email="tenantadmin@example.com",
            role="owner",
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=168),
            max_uses=1,
            used_count=0,
            status=InviteStatus.pending.value,
            invite_type=InviteType.tenant_admin,
            tenant_name="New Tenant",
            tenant_slug="new-tenant",
            created_by=user.id,
        )

        # NULL-tenant invites are restricted by RLS to rag_platform, so mock the lookup for rag_test
        with patch("app.api.v1.invites.InviteRepository.get_by_token_hash", AsyncMock(return_value=invite)):
            response = await client.get(f"/tenants/auth/invites/{raw_token}")
        assert response.status_code == 200
        data = response.json()
        assert data["tenant_name"] == "New Tenant"
        assert data["tenant_slug"] == "new-tenant"
        assert data["tenant_id"] == "pending-new-tenant"

    async def test_accept_invite_new_user(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant.id,
            email="newuser@example.com",
            role="member",
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=72),
            max_uses=1,
            used_count=0,
            status=InviteStatus.pending.value,
            created_by=user.id,
        )
        db.add(invite)
        await db.commit()

        response = await client.post(
            "/tenants/auth/invites/accept",
            json={
                "token": raw_token,
                "password": "NewUser@123",
                "full_name": "New User",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data

    async def test_accept_invite_existing_user(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, tenant2: Tenant, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        # Switch transaction-local tenant context to tenant2 before inserting tenant2's invite
        from app.db.session import set_tenant_context
        await set_tenant_context(db, tenant2.id)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant2.id,
            email=user.email,
            role="admin",
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=72),
            max_uses=1,
            used_count=0,
            status=InviteStatus.pending.value,
            created_by=user.id,
        )
        db.add(invite)
        await db.flush()

        response = await client.post(
            "/tenants/auth/invites/accept",
            json={
                "token": raw_token,
                "password": "UserPass@123",
                "full_name": "Updated Name",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data

    async def test_accept_invite_already_member(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant.id,
            email=user.email,
            role="member",
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=72),
            max_uses=1,
            used_count=0,
            status=InviteStatus.pending.value,
            created_by=user.id,
        )
        db.add(invite)
        await db.commit()

        response = await client.post(
            "/tenants/auth/invites/accept",
            json={
                "token": raw_token,
                "password": "UserPass@123",
                "full_name": "New User",
            },
        )

        assert response.status_code == 409

    async def test_accept_invite_expired(
        self, client: httpx.AsyncClient, tenant: Tenant, db: AsyncSession, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        raw_token = generate_token_hash()
        token_hash = hash_token(raw_token)
        # Set created_at to 2 hours ago, expires_at to 1 hour ago
        created_at = datetime.now(timezone.utc) - timedelta(hours=2)
        expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        invite = Invite(
            id=uuid4(),
            tenant_id=tenant.id,
            email="expired@example.com",
            role="member",
            token_hash=token_hash,
            expires_at=expires_at,
            max_uses=1,
            used_count=0,
            status=InviteStatus.pending.value,
            created_by=user.id,
            created_at=created_at,
        )
        db.add(invite)
        await db.commit()

        response = await client.post(
            "/tenants/auth/invites/accept",
            json={"token": raw_token, "password": "Pass@123", "full_name": "User"},
        )
        assert response.status_code == 410

    async def test_accept_invite_invalid_token(
        self, client: httpx.AsyncClient
    ) -> None:
        response = await client.post(
            "/tenants/auth/invites/accept",
            json={"token": "invalid_token", "password": "Pass@123", "full_name": "User"},
        )
        assert response.status_code == 404


class TestSuperadminInviteEndpoints:
    """Test superadmin tenant-admin invite endpoints."""

    async def test_superadmin_invite_tenant_admin(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "newtenantadmin@example.com",
                "tenant_name": "New Corp",
                "tenant_slug": "new-corp",
                "expires_in_hours": 168,
            },
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["invite_id"]
        assert "invite_url" in data
        assert data["expires_at"]

    async def test_superadmin_invite_duplicate_slug(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant: Tenant
    ) -> None:
        response = await client.post(
            "/platform/tenant-admins/invite",
            json={
                "email": "new@example.com",
                "tenant_name": "Duplicate",
                "tenant_slug": platform_tenant.slug,
            },
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 409

    async def test_superadmin_list_tenant_admin_invites(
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

    async def test_superadmin_list_tenants(
        self, client: httpx.AsyncClient, superadmin_token: str
    ) -> None:
        response = await client.get(
            "/platform/tenants",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "tenants" in data
        assert "total" in data

    async def test_superadmin_update_tenant_status(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant: Tenant
    ) -> None:
        response = await client.patch(
            f"/platform/tenants/{platform_tenant.id}",
            json={"status": "suspended"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "suspended"

    async def test_superadmin_delete_tenant(
        self, client: httpx.AsyncClient, superadmin_token: str, platform_tenant2: Tenant
    ) -> None:
        response = await client.delete(
            f"/platform/tenants/{platform_tenant2.id}?force=false",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 204