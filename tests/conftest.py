from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timezone
import hashlib
import secrets
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.main import app
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.session import get_db as get_db_session
from app.db.base import Base
from app.models.document import Document, DocumentStatus
from app.models.folder import Folder
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.models.group import Group, GroupMember
from app.models.invite import Invite, InviteStatus, InviteType
from app.models.chunk import Chunk, EmbeddingMeta
from app.models.job import IngestionJob, JobStatus
from app.models.audit import AuditLog
from app.api.deps import get_db as get_db_dep
from app.db.engine import engine
from app.db.session import get_db as get_db_session, set_tenant_context

SYSTEM_TENANT_ID = UUID("00000000-0000-0000-0000-000000000000")


@pytest.fixture(autouse=True)
def disable_rate_limit():
    """Disable rate limiting for tests."""
    from app.core.rate_limit import limiter
    original_enabled = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = original_enabled


@pytest_asyncio.fixture(scope="session", autouse=True)
async def create_tables() -> AsyncIterator[None]:
    """Create all tables once at the start of the test session using migration user."""
    settings = get_settings()
    # Use migration URL with rag_migrate user for table creation
    test_engine = create_async_engine(
        settings.database_migration_url,
        poolclass=NullPool,
    )
    try:
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        # Create system tenant for superadmin tests
        async with test_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, status, created_at, updated_at) "
                    "VALUES (:id, 'System', 'system', 'active', NOW(), NOW()) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"id": SYSTEM_TENANT_ID},
            )
        yield
    finally:
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await test_engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def db() -> AsyncIterator[AsyncSession]:
    """Create a fresh database session for each test with transaction rollback."""
    # Use the default app engine (rag_app) for test sessions
    async with engine.connect() as conn:
        transaction = await conn.begin()
        # Create session with proper transaction handling
        session = AsyncSession(
            bind=conn, 
            expire_on_commit=False, 
            join_transaction_mode="create_savepoint"
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest_asyncio.fixture(scope="function")
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Create a test client with database dependency override."""
    app.dependency_overrides[get_db_dep] = lambda: db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def tenant(db: AsyncSession) -> Tenant:
    tenant = Tenant(
        id=uuid4(),
        name="Test Tenant",
        slug=f"test-tenant-{uuid4().hex[:8]}",
        status="active",
    )
    db.add(tenant)
    await db.flush()
    await db.refresh(tenant)
    return tenant


@pytest_asyncio.fixture
async def tenant2(db: AsyncSession) -> Tenant:
    tenant = Tenant(
        id=uuid4(),
        name="Second Tenant",
        slug=f"second-tenant-{uuid4().hex[:8]}",
        status="active",
    )
    db.add(tenant)
    await db.flush()
    return tenant


@pytest_asyncio.fixture
async def superadmin_user(db: AsyncSession) -> User:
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
    return user


@pytest_asyncio.fixture
async def tenant_admin_user(db: AsyncSession, tenant) -> tuple[User, TenantMember]:
    user_id = uuid4()
    user = User(
        id=user_id,
        email="tenantadmin@example.com",
        password_hash=hash_password("TenantAdmin@123"),
        full_name="Tenant Admin",
        is_active=True,
    )
    db.add(user)
    await db.commit()

    member = TenantMember(
        id=uuid4(),
        tenant_id=tenant.id,
        user_id=user_id,
        role=MemberRole.owner,
        clearance=3,
        status=MemberStatus.active,
    )
    db.add(member)
    await db.commit()
    return user, member


@pytest_asyncio.fixture
async def regular_user(db: AsyncSession, tenant) -> tuple[User, TenantMember]:
    user_id = uuid4()
    user = User(
        id=user_id,
        email="user@example.com",
        password_hash=hash_password("UserPass@123"),
        full_name="Regular User",
        is_active=True,
    )
    db.add(user)
    await db.commit()

    member = TenantMember(
        id=uuid4(),
        tenant_id=tenant.id,
        user_id=user_id,
        role=MemberRole.member,
        clearance=1,
        status=MemberStatus.active,
    )
    db.add(member)
    await db.commit()
    return user, member


@pytest_asyncio.fixture
async def folder(db: AsyncSession, tenant, tenant_admin_user: tuple) -> UUID:
    user, _ = tenant_admin_user
    folder = Folder(
        id=uuid4(),
        tenant_id=tenant.id,
        name="Test Folder",
        path="/test-folder",
        sensitivity=0,
        created_by=user.id,
    )
    db.add(folder)
    await db.commit()
    return folder.id


@pytest_asyncio.fixture
async def document(db: AsyncSession, tenant, folder, tenant_admin_user: tuple) -> UUID:
    user, _ = tenant_admin_user
    doc = Document(
        id=uuid4(),
        tenant_id=tenant.id,
        folder_id=folder,
        title="Test Document",
        filename="test.txt",
        mime_type="text/plain",
        size_bytes=100,
        sha256=hashlib.sha256(b"test").hexdigest(),
        storage_path="/storage/test.txt",
        sensitivity=0,
        owner_id=user.id,
        status="pending",
    )
    db.add(doc)
    await db.flush()
    return doc.id


@pytest_asyncio.fixture
async def document2(db: AsyncSession, tenant, tenant_admin_user: tuple) -> UUID:
    user, _ = tenant_admin_user
    doc = Document(
        id=uuid4(),
        tenant_id=tenant.id,
        title="Another Document",
        filename="another.txt",
        mime_type="text/plain",
        size_bytes=200,
        sha256=hashlib.sha256(b"another").hexdigest(),
        storage_path="/storage/another.txt",
        sensitivity=0,
        owner_id=user.id,
        status="ready",
    )
    db.add(doc)
    await db.flush()
    return doc.id


@pytest_asyncio.fixture
async def tenant2_document(db: AsyncSession, tenant2) -> UUID:
    # Create a user in tenant2 to own the document
    user_id = uuid4()
    user = User(
        id=user_id,
        email="tenant2user@example.com",
        password_hash=hash_password("UserPass@123"),
        full_name="Tenant 2 User",
        is_active=True,
    )
    db.add(user)
    await db.flush()

    member = TenantMember(
        id=uuid4(),
        tenant_id=tenant2.id,
        user_id=user_id,
        role=MemberRole.member,
        clearance=1,
        status=MemberStatus.active,
    )
    db.add(member)
    await db.flush()

    doc = Document(
        id=uuid4(),
        tenant_id=tenant2.id,
        title="Tenant 2 Doc",
        filename="t2.txt",
        mime_type="text/plain",
        size_bytes=50,
        sha256=hashlib.sha256(b"tenant2").hexdigest(),
        storage_path="/storage/t2.txt",
        sensitivity=0,
        owner_id=user_id,
        status="ready",
    )
    db.add(doc)
    await db.flush()
    return doc.id


@pytest_asyncio.fixture
async def sample_file() -> bytes:
    return b"Test document content for testing"


@pytest_asyncio.fixture
async def pdf_file() -> bytes:
    return b"%PDF-1.4\n%Test PDF content"


@pytest_asyncio.fixture
async def superadmin_token(client: httpx.AsyncClient, superadmin_user) -> str:
    response = await client.post(
        "/auth/login",
        json={"email": "superadmin@example.com", "password": "SuperAdmin@123"},
    )
    return response.json()["access_token"]


@pytest_asyncio.fixture
async def tenant_admin_token(client: httpx.AsyncClient, tenant_admin_user: tuple) -> str:
    user, _ = tenant_admin_user
    response = await client.post(
        "/auth/login",
        json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": "test-tenant"},
    )
    return response.json()["access_token"]


@pytest_asyncio.fixture
async def regular_user_token(client: httpx.AsyncClient, regular_user: tuple) -> str:
    user, _ = regular_user
    response = await client.post(
        "/auth/login",
        json={"email": "user@example.com", "password": "UserPass@123", "tenant_slug": "test-tenant"},
    )
    return response.json()["access_token"]


@pytest_asyncio.fixture
async def group(db: AsyncSession, tenant) -> UUID:
    group = Group(
        id=uuid4(),
        tenant_id=tenant.id,
        name="Test Group",
        description="Test group",
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    return group.id