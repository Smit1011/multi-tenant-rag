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
from app.models.document import Document, DocumentStatus
from app.models.folder import Folder
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.models.group import Group, GroupMember
from app.models.invite import Invite, InviteStatus, InviteType
from app.models.chunk import Chunk, EmbeddingMeta
from app.models.job import IngestionJob, JobStatus
from app.models.audit import AuditLog
from app.api.deps import get_db as get_db_dep, get_platform_db as get_platform_db_dep
from app.db.session import get_db as get_db_session, set_tenant_context
from app.db.safety import require_test_database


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
    """Verify the dedicated test database has been migrated."""
    settings = get_settings()

    if not settings.test_database_url:
        raise RuntimeError("TEST_DATABASE_URL is not configured.")

    if not settings.test_migration_database_url:
        raise RuntimeError("TEST_MIGRATION_DATABASE_URL is not configured.")

    require_test_database(
        settings.test_database_url,
        "pytest application connection",
        expected_username="rag_test",
    )
    require_test_database(
        settings.test_migration_database_url,
        "pytest migration connection",
        expected_username="rag_migrate",
    )

    verify_engine = create_async_engine(
        settings.test_database_url,
        poolclass=NullPool,
    )

    try:
        async with verify_engine.connect() as conn:
            result = await conn.execute(
                text("SELECT to_regclass('public.alembic_version')")
            )
            if result.scalar_one_or_none() is None:
                raise RuntimeError(
                    "Test database is not migrated. Apply Alembic migrations "
                    "to multi_tenant_rag_test before running pytest."
                )

            result = await conn.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
            if result.scalar_one_or_none() is None:
                raise RuntimeError("pgvector is missing from the test database.")

        yield
    finally:
        await verify_engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def db() -> AsyncIterator[AsyncSession]:
    """Use the dedicated test database with transaction rollback."""
    settings = get_settings()

    if not settings.test_database_url:
        raise RuntimeError("TEST_DATABASE_URL is not configured.")

    require_test_database(
        settings.test_database_url,
        "pytest database session",
        expected_username="rag_test",
    )

    test_engine = create_async_engine(
        settings.test_database_url,
        poolclass=NullPool,
    )

    try:
        async with test_engine.connect() as conn:
            transaction = await conn.begin()
            session = AsyncSession(
                bind=conn,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
            try:
                yield session
            finally:
                await session.close()
                await transaction.rollback()
    finally:
        await test_engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Create a test client with database dependency override."""
    app.dependency_overrides[get_db_dep] = lambda: db
    app.dependency_overrides[get_platform_db_dep] = lambda: db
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