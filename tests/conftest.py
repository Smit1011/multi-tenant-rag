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
async def platform_db(db: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Use the dedicated test database as rag_platform with transaction rollback."""
    settings = get_settings()

    if not settings.test_database_platform_url:
        yield db
        return

    require_test_database(
        settings.test_database_platform_url,
        "pytest platform database session",
        expected_username="rag_platform",
    )

    platform_engine = create_async_engine(
        settings.test_database_platform_url,
        poolclass=NullPool,
    )

    try:
        async with platform_engine.connect() as conn:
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
        await platform_engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def client(db: AsyncSession, platform_db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Create a test client with database dependency override."""
    import app.db.session as db_session

    class _TestSessionProxy:
        def __init__(self, session: AsyncSession) -> None:
            self._session = session

        def begin(self):
            return self._session.begin_nested()

        def __getattr__(self, name: str):
            return getattr(self._session, name)

    class _TestSessionCtx:
        def __init__(self, session: AsyncSession) -> None:
            self._proxy = _TestSessionProxy(session)

        async def __aenter__(self) -> _TestSessionProxy:
            return self._proxy

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

    orig_platform_factory = db_session.platform_session_factory
    orig_async_factory = db_session.async_session_factory
    orig_get_platform_factory = db_session.get_platform_session_factory

    db_session.platform_session_factory = None
    db_session.async_session_factory = lambda: _TestSessionCtx(db)
    db_session.get_platform_session_factory = lambda: (lambda: _TestSessionCtx(platform_db))

    app.dependency_overrides[get_db_dep] = lambda: db
    app.dependency_overrides[get_platform_db_dep] = lambda: platform_db
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        db_session.platform_session_factory = orig_platform_factory
        db_session.async_session_factory = orig_async_factory
        db_session.get_platform_session_factory = orig_get_platform_factory


@pytest_asyncio.fixture
async def platform_tenant(platform_db: AsyncSession) -> Tenant:
    tenant = Tenant(
        id=uuid4(),
        name="Platform Test Tenant",
        slug=f"platform-tenant-{uuid4().hex[:8]}",
        status="active",
    )
    platform_db.add(tenant)
    await platform_db.flush()
    await platform_db.refresh(tenant)
    return tenant


@pytest_asyncio.fixture
async def platform_tenant2(platform_db: AsyncSession) -> Tenant:
    tenant = Tenant(
        id=uuid4(),
        name="Platform Second Tenant",
        slug=f"platform-tenant2-{uuid4().hex[:8]}",
        status="active",
    )
    platform_db.add(tenant)
    await platform_db.flush()
    await platform_db.refresh(tenant)
    return tenant


@pytest_asyncio.fixture
async def tenant(db: AsyncSession) -> Tenant:
    from app.db.session import set_tenant_context
    tenant_id = uuid4()
    await set_tenant_context(db, tenant_id)
    tenant = Tenant(
        id=tenant_id,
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
    from app.db.session import set_tenant_context
    tenant_id = uuid4()
    await set_tenant_context(db, tenant_id)
    tenant = Tenant(
        id=tenant_id,
        name="Second Tenant",
        slug=f"second-tenant-{uuid4().hex[:8]}",
        status="active",
    )
    db.add(tenant)
    await db.flush()
    return tenant


@pytest_asyncio.fixture(scope="session")
async def superadmin_user(create_tables) -> AsyncIterator[User]:
    from sqlalchemy import select
    from app.db.session import set_tenant_context

    settings = get_settings()
    if not settings.test_database_url:
        raise RuntimeError("TEST_DATABASE_URL is not configured.")

    engine = create_async_engine(settings.test_database_url, poolclass=NullPool)
    created_user_id = None
    created_system_tenant = False
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            await set_tenant_context(session, SYSTEM_TENANT_ID)
            if await session.get(Tenant, SYSTEM_TENANT_ID) is None:
                session.add(
                    Tenant(
                        id=SYSTEM_TENANT_ID,
                        name="System",
                        slug="system",
                        status="active",
                    )
                )
                created_system_tenant = True
                await session.flush()

            result = await session.execute(
                select(User).where(User.email == "superadmin@example.com")
            )
            user = result.scalar_one_or_none()
            if user is None:
                user = User(
                    id=uuid4(),
                    email="superadmin@example.com",
                    password_hash=hash_password("SuperAdmin@123"),
                    full_name="Super Admin",
                    is_active=True,
                    is_superadmin=True,
                )
                session.add(user)
                created_user_id = user.id
            await session.commit()

        yield user
    finally:
        if created_user_id is not None or created_system_tenant:
            async with AsyncSession(engine, expire_on_commit=False) as cleanup_session:
                await set_tenant_context(cleanup_session, SYSTEM_TENANT_ID)
                if created_user_id is not None:
                    existing_user = await cleanup_session.get(User, created_user_id)
                    if existing_user is not None:
                        await cleanup_session.delete(existing_user)
                if created_system_tenant:
                    existing_tenant = await cleanup_session.get(Tenant, SYSTEM_TENANT_ID)
                    if existing_tenant is not None:
                        await cleanup_session.delete(existing_tenant)
                await cleanup_session.commit()
        await engine.dispose()


@pytest_asyncio.fixture
async def tenant_admin_user(db: AsyncSession, tenant) -> tuple[User, TenantMember]:
    from app.db.session import set_tenant_context
    user_id = uuid4()
    user = User(
        id=user_id,
        email="tenantadmin@example.com",
        password_hash=hash_password("TenantAdmin@123"),
        full_name="Tenant Admin",
        is_active=True,
    )
    db.add(user)
    await db.flush()

    await set_tenant_context(db, tenant.id)
    member = TenantMember(
        id=uuid4(),
        tenant_id=tenant.id,
        user_id=user_id,
        role=MemberRole.owner,
        clearance=3,
        status=MemberStatus.active,
    )
    db.add(member)
    await db.flush()
    return user, member


@pytest_asyncio.fixture
async def regular_user(db: AsyncSession, tenant) -> tuple[User, TenantMember]:
    from app.db.session import set_tenant_context
    user_id = uuid4()
    user = User(
        id=user_id,
        email="user@example.com",
        password_hash=hash_password("UserPass@123"),
        full_name="Regular User",
        is_active=True,
    )
    db.add(user)
    await db.flush()

    await set_tenant_context(db, tenant.id)
    member = TenantMember(
        id=uuid4(),
        tenant_id=tenant.id,
        user_id=user_id,
        role=MemberRole.member,
        clearance=1,
        status=MemberStatus.active,
    )
    db.add(member)
    await db.flush()
    return user, member


@pytest_asyncio.fixture
async def folder(db: AsyncSession, tenant, tenant_admin_user: tuple) -> UUID:
    from app.db.session import set_tenant_context
    user, _ = tenant_admin_user
    await set_tenant_context(db, tenant.id)
    folder = Folder(
        id=uuid4(),
        tenant_id=tenant.id,
        name="Test Folder",
        path="/test-folder",
        sensitivity=0,
        created_by=user.id,
    )
    db.add(folder)
    await db.flush()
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
async def tenant_admin_token(client: httpx.AsyncClient, tenant: Tenant, tenant_admin_user: tuple) -> str:
    user, _ = tenant_admin_user
    response = await client.post(
        "/auth/login",
        json={"email": "tenantadmin@example.com", "password": "TenantAdmin@123", "tenant_slug": tenant.slug},
    )
    return response.json()["access_token"]


@pytest_asyncio.fixture
async def regular_user_token(client: httpx.AsyncClient, tenant: Tenant, regular_user: tuple) -> str:
    user, _ = regular_user
    response = await client.post(
        "/auth/login",
        json={"email": "user@example.com", "password": "UserPass@123", "tenant_slug": tenant.slug},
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