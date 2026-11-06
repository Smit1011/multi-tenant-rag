from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.invite import Invite, InviteStatus, InviteType
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User


class TestAuthEndpoints:
    """Test authentication endpoints."""

    @pytest.fixture
    async def superadmin_user(self, db: AsyncSession) -> User:
        user = User(
            id=uuid4(),
            email="superadmin@example.com",
            password_hash=hash_password("SuperAdmin@123"),
            full_name="Super Admin",
            is_active=True,
            is_superadmin=True,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user

    @pytest.fixture
    async def tenant_admin_user(self, db: AsyncSession, tenant: Tenant) -> tuple[User, TenantMember]:
        user = User(
            id=uuid4(),
            email="tenantadmin@example.com",
            password_hash=hash_password("TenantAdmin@123"),
            full_name="Tenant Admin",
            is_active=True,
        )
        db.add(user)
        await db.flush()

        member = TenantMember(
            id=uuid4(),
            tenant_id=tenant.id,
            user_id=user.id,
            role=MemberRole.owner,
            clearance=3,
            status=MemberStatus.active,
        )
        db.add(member)
        await db.commit()
        await db.refresh(user)
        return user, member

    @pytest.fixture
    async def regular_user(self, db: AsyncSession, tenant: Tenant) -> tuple[User, TenantMember]:
        user = User(
            id=uuid4(),
            email="user@example.com",
            password_hash=hash_password("UserPass@123"),
            full_name="Regular User",
            is_active=True,
        )
        db.add(user)
        await db.flush()

        member = TenantMember(
            id=uuid4(),
            tenant_id=tenant.id,
            user_id=user.id,
            role=MemberRole.member,
            clearance=1,
            status=MemberStatus.active,
        )
        db.add(member)
        await db.commit()
        await db.refresh(user)
        return user, member

    async def test_login_superadmin_success(
        self, client: httpx.AsyncClient, superadmin_user: User
    ) -> None:
        response = await client.post(
            "/auth/login",
            json={"email": "superadmin@example.com", "password": "SuperAdmin@123"},
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["token_type"] == "bearer"

    async def test_login_tenant_admin_success(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = tenant_admin_user
        response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data

    async def test_login_without_tenant_slug_uses_first_tenant(
        self, client: httpx.AsyncClient, regular_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = regular_user
        response = await client.post(
            "/auth/login",
            json={"email": "user@example.com", "password": "UserPass@123"},
        )

        assert response.status_code == 200

    async def test_login_invalid_password(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "WrongPassword", "tenant_slug": "test-tenant"},
        )

        assert response.status_code == 401
        assert response.json()["detail"] == "Invalid credentials"

    async def test_login_nonexistent_user(
        self, client: httpx.AsyncClient
    ) -> None:
        response = await client.post(
            "/auth/login",
            json={"email": "nonexistent@example.com", "password": "Password123"},
        )

        assert response.status_code == 401

    async def test_login_inactive_user(
        self, client: httpx.AsyncClient, db: AsyncSession
    ) -> None:
        user = User(
            id=uuid4(),
            email="inactive@example.com",
            password_hash=hash_password("Password123"),
            is_active=False,
        )
        db.add(user)
        await db.commit()

        response = await client.post(
            "/auth/login",
            json={"email": "inactive@example.com", "password": "Password123"},
        )

        assert response.status_code == 403

    async def test_refresh_token_success(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = tenant_admin_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        refresh_token = login_response.json()["refresh_token"]

        response = await client.post(
            "/auth/refresh",
            json={"refresh_token": refresh_token},
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["refresh_token"] != refresh_token

    async def test_refresh_token_reuse_detection(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember], db: AsyncSession
    ) -> None:
        user, _ = tenant_admin_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        refresh_token = login_response.json()["refresh_token"]

        # First refresh
        response1 = await client.post("/auth/refresh", json={"refresh_token": refresh_token})
        assert response1.status_code == 200
        new_refresh = response1.json()["refresh_token"]

        # Try to reuse old token
        response2 = await client.post("/auth/refresh", json={"refresh_token": refresh_token})
        assert response2.status_code == 401
        assert "reuse detected" in response2.json()["detail"].lower()

    async def test_refresh_token_expired(
        self, client: httpx.AsyncClient, db: AsyncSession, tenant_admin_user: tuple[User, TenantMember], tenant: Tenant
    ) -> None:
        from app.models.user import RefreshToken
        user, member = tenant_admin_user
        
        # Create expired refresh token with created_at before expires_at
        family_id = uuid4()
        token = "expired_token"
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        created_at = datetime.now(timezone.utc) - timedelta(days=2)
        expires_at = datetime.now(timezone.utc) - timedelta(days=1)
        refresh_token_obj = RefreshToken(
            user_id=user.id,
            tenant_id=member.tenant_id,
            token_hash=token_hash,
            family_id=family_id,
            expires_at=expires_at,
            created_at=created_at,
        )
        db.add(refresh_token_obj)
        await db.commit()

        response = await client.post("/auth/refresh", json={"refresh_token": token})
        assert response.status_code == 401

    async def test_logout_revokes_token(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = tenant_admin_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        refresh_token = login_response.json()["refresh_token"]

        response = await client.post("/auth/logout", json={"refresh_token": refresh_token})
        assert response.status_code == 200

        # Try to use revoked token
        response = await client.post("/auth/refresh", json={"refresh_token": refresh_token})
        assert response.status_code == 401

    async def test_switch_tenant_success(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember], tenant2: Tenant, db: AsyncSession
    ) -> None:
        user, member = tenant_admin_user
        # Add user to second tenant
        from app.models.tenant import TenantMember as TM, MemberRole as MR, MemberStatus as MS
        member2 = TM(
            id=uuid4(),
            tenant_id=tenant2.id,
            user_id=user.id,
            role=MR.member,
            clearance=1,
            status=MS.active,
        )
        db.add(member2)
        await db.commit()
        
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        access_token = login_response.json()["access_token"]

        response = await client.post(
            "/auth/switch-tenant",
            json={"tenant_slug": tenant2.slug},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data

    async def test_switch_tenant_not_member(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember], tenant2: Tenant
    ) -> None:
        user, _ = tenant_admin_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        access_token = login_response.json()["access_token"]

        response = await client.post(
            "/auth/switch-tenant",
            json={"tenant_slug": tenant2.slug},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == 403

    async def test_get_me(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = tenant_admin_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        access_token = login_response.json()["access_token"]

        response = await client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "tenantadmin@example.com"
        assert "memberships" in data

    async def test_password_reset_request(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        response = await client.post(
            "/auth/password/reset",
            json={"email": "tenantadmin@example.com"},
        )
        assert response.status_code == 202

    async def test_password_reset_invalid_token(
        self, client: httpx.AsyncClient
    ) -> None:
        response = await client.post(
            "/auth/password/reset/confirm",
            json={"token": "invalid_token", "password": "NewPass@123"},
        )
        assert response.status_code == 400

    async def test_change_password_success(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = tenant_admin_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        access_token = login_response.json()["access_token"]

        response = await client.post(
            "/auth/password/change",
            json={"current_password": "TenantAdmin@123", "new_password": "NewPass@123"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == 200

    async def test_change_password_wrong_current(
        self, client: httpx.AsyncClient, tenant_admin_user: tuple[User, TenantMember]
    ) -> None:
        user, _ = tenant_admin_user
        login_response = await client.post(
            "/auth/login",
            json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
        )
        access_token = login_response.json()["access_token"]

        response = await client.post(
            "/auth/password/change",
            json={"current_password": "WrongPass", "new_password": "NewPass@123"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == 400


class TestPasswordHashing:
    """Test password hashing and verification."""

    def test_hash_password_returns_hash(self) -> None:
        password = "TestPass@123"
        hash_result = hash_password(password)
        assert isinstance(hash_result, str)
        assert len(hash_result) > 0
        assert hash_result != password

    def test_verify_password_correct(self) -> None:
        password = "TestPass@123"
        hash_result = hash_password(password)
        assert verify_password(password, hash_result) is True

    def test_verify_password_incorrect(self) -> None:
        password = "TestPass@123"
        hash_result = hash_password(password)
        assert verify_password("WrongPass@123", hash_result) is False

    def test_different_passwords_produce_different_hashes(self) -> None:
        password = "TestPass@123"
        hash1 = hash_password(password)
        hash2 = hash_password(password)
        assert hash1 != hash2  # bcrypt uses salt


class TestTokenCreation:
    """Test JWT token creation and validation."""

    def test_create_access_token(self) -> None:
        token, jti = create_access_token(
            user_id=str(uuid4()),
            tenant_id=str(uuid4()),
            roles=["owner"],
            groups=[],
            clearance=3,
            membership_status="active",
            acl_version=1,
            permission_version=1,
        )
        assert isinstance(token, str)
        assert len(token) > 0
        assert len(jti) > 0

    def test_create_refresh_token(self) -> None:
        token, jti = create_refresh_token(
            user_id=str(uuid4()),
            tenant_id=str(uuid4()),
            family_id=str(uuid4()),
        )
        assert isinstance(token, str)
        assert len(token) > 0

    def test_hash_token(self) -> None:
        token = "test_token_123"
        hash1 = hash_token(token)
        hash2 = hash_token(token)
        assert hash1 == hash2
        assert len(hash1) == 64  # SHA-256 hex

    def test_generate_token_hash(self) -> None:
        token = secrets.token_urlsafe(32)
        assert len(token) > 0


class TestSecurityUtilities:
    """Test security utility functions."""

    def test_create_token_family(self) -> None:
        from app.core.security import create_token_family
        family_id = create_token_family()
        assert len(family_id) > 0

    def test_hash_token_consistency(self) -> None:
        token = "test_token"
        h1 = hash_token(token)
        h2 = hash_token(token)
        assert h1 == h2


# Additional fixtures needed
@pytest.fixture
async def tenant2(db: AsyncSession) -> Tenant:
    tenant = Tenant(
        id=uuid4(),
        name="Second Tenant",
        slug="second-tenant",
        status="active",
    )
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)
    return tenant