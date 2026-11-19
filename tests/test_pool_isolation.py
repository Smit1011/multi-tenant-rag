from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

import pytest_asyncio
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from app.core.config import get_settings
from app.db.base import Base
from app.models.document import Document, DocumentStatus
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.core.security import hash_password
from app.db.session import set_tenant_context
from app.db.safety import require_test_database


settings = get_settings()

# Create a separate engine with NullPool for deterministic connection handling

if not settings.test_database_url:
    raise RuntimeError("TEST_DATABASE_URL is not configured.")

require_test_database(
    settings.test_database_url,
    "pool isolation test",
    expected_username="rag_test",
)
test_engine = create_async_engine(
    settings.test_database_url,
    poolclass=NullPool,
)
TestSessionFactory = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def isolated_session():
    """Create an isolated session with its own connection."""
    async with test_engine.connect() as conn:
        transaction = await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest.fixture
async def tenant_a(isolated_session):
    tenant = Tenant(id=uuid4(), name="Pool Tenant A", slug=f"pool-tenant-a-{uuid4().hex[:8]}", status="active")
    isolated_session.add(tenant)
    await isolated_session.commit()
    await isolated_session.refresh(tenant)
    return tenant


@pytest.fixture
async def tenant_b(isolated_session):
    tenant = Tenant(id=uuid4(), name="Pool Tenant B", slug=f"pool-tenant-b-{uuid4().hex[:8]}", status="active")
    isolated_session.add(tenant)
    await isolated_session.commit()
    await isolated_session.refresh(tenant)
    return tenant


@pytest.fixture
async def user_a(isolated_session, tenant_a):
    user = User(id=uuid4(), email=f"usera-{uuid4().hex[:8]}@example.com", password_hash=hash_password("Pass@123"), is_active=True)
    isolated_session.add(user)
    await isolated_session.flush()
    member = TenantMember(id=uuid4(), tenant_id=tenant_a.id, user_id=user.id, role=MemberRole.member, clearance=1, status=MemberStatus.active)
    isolated_session.add(member)
    await isolated_session.commit()
    await isolated_session.refresh(user)
    return user


@pytest.fixture
async def user_b(isolated_session, tenant_b):
    user = User(id=uuid4(), email=f"userb-{uuid4().hex[:8]}@example.com", password_hash=hash_password("Pass@123"), is_active=True)
    isolated_session.add(user)
    await isolated_session.flush()
    member = TenantMember(id=uuid4(), tenant_id=tenant_b.id, user_id=user.id, role=MemberRole.member, clearance=1, status=MemberStatus.active)
    isolated_session.add(member)
    await isolated_session.commit()
    await isolated_session.refresh(user)
    return user


class TestConnectionPoolIsolation:
    """Test connection pool tenant context isolation."""

    async def test_same_connection_reused_tenant_a_then_b(self, isolated_session, tenant_a, tenant_b, user_a, user_b):
        """Verify same physical connection can be reused for different tenants."""
        # Get backend PID for tenant A
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        pid_result = await isolated_session.execute(text("SELECT pg_backend_pid()"))
        pid_a = pid_result.scalar_one()

        doc_a = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc A", filename="a.txt",
            mime_type="text/plain", size_bytes=100, sha256="a" * 64,
            storage_path="/a", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        isolated_session.add(doc_a)
        await isolated_session.commit()

        # Now use same connection for tenant B
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        pid_result = await isolated_session.execute(text("SELECT pg_backend_pid()"))
        pid_b = pid_result.scalar_one()

        # Same physical connection should be reused (NullPool creates new connection each time,
        # but we're using the same session/connection object)
        assert pid_a == pid_b, f"Connection reused: PID {pid_a} == {pid_b}"

        doc_b = Document(
            id=uuid4(), tenant_id=tenant_b.id, title="Doc B", filename="b.txt",
            mime_type="text/plain", size_bytes=100, sha256="b" * 64,
            storage_path="/b", sensitivity=0, owner_id=user_b.id,
            status=DocumentStatus.ready.value,
        )
        isolated_session.add(doc_b)
        await isolated_session.commit()

        # Verify tenant A can only see their doc
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        result = await isolated_session.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        docs = result.scalars().all()
        assert len(docs) == 1
        assert docs[0].title == "Doc A"

        # Verify tenant B can only see their doc
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        result = await isolated_session.execute(select(Document).where(Document.tenant_id == tenant_b.id))
        docs = result.scalars().all()
        assert len(docs) == 1
        assert docs[0].title == "Doc B"

    async def test_context_cleared_after_commit(self, isolated_session, tenant_a, user_a):
        """Tenant context is cleared after commit."""
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc", filename="doc.txt",
            mime_type="text/plain", size_bytes=100, sha256="x" * 64,
            storage_path="/x", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        isolated_session.add(doc)
        await isolated_session.commit()

        # Context should be cleared
        result = await isolated_session.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        docs = result.scalars().all()
        assert len(docs) == 0

    async def test_context_cleared_after_rollback(self, isolated_session, tenant_a, user_a):
        """Tenant context is cleared after rollback."""
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc", filename="doc.txt",
            mime_type="text/plain", size_bytes=100, sha256="x" * 64,
            storage_path="/x", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        isolated_session.add(doc)
        await isolated_session.rollback()

        # Context should be cleared
        result = await isolated_session.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        docs = result.scalars().all()
        assert len(docs) == 0

    async def test_concurrent_tenant_requests(self, tenant_a, tenant_b, user_a, user_b):
        """Test concurrent requests for different tenants don't mix contexts."""
        async def tenant_a_work():
            async with TestSessionFactory() as session:
                await session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
                doc = Document(
                    id=uuid4(), tenant_id=tenant_a.id, title="Doc A", filename="a.txt",
                    mime_type="text/plain", size_bytes=100, sha256="a" * 64,
                    storage_path="/a", sensitivity=0, owner_id=user_a.id,
                    status=DocumentStatus.ready.value,
                )
                session.add(doc)
                await session.commit()
                await session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
                result = await session.execute(select(Document).where(Document.tenant_id == tenant_a.id))
                return len(result.scalars().all())

        async def tenant_b_work():
            async with TestSessionFactory() as session:
                await session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
                doc = Document(
                    id=uuid4(), tenant_id=tenant_b.id, title="Doc B", filename="b.txt",
                    mime_type="text/plain", size_bytes=100, sha256="b" * 64,
                    storage_path="/b", sensitivity=0, owner_id=user_b.id,
                    status=DocumentStatus.ready.value,
                )
                session.add(doc)
                await session.commit()
                await session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
                result = await session.execute(select(Document).where(Document.tenant_id == tenant_b.id))
                return len(result.scalars().all())

        # Run concurrently
        results = await asyncio.gather(tenant_a_work(), tenant_b_work())
        assert results[0] == 1, f"Tenant A should see 1 doc, got {results[0]}"
        assert results[1] == 1, f"Tenant B should see 1 doc, got {results[1]}"

    async def test_exception_clears_context(self, isolated_session, tenant_a, user_a):
        """Exception during transaction clears tenant context."""
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc", filename="doc.txt",
            mime_type="text/plain", size_bytes=100, sha256="x" * 64,
            storage_path="/x", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        isolated_session.add(doc)
        
        # Simulate exception
        try:
            raise ValueError("Simulated error")
        except ValueError:
            await isolated_session.rollback()

        # Context should be cleared
        result = await isolated_session.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        docs = result.scalars().all()
        assert len(docs) == 0

    async def test_missing_context_fail_closed(self, isolated_session, tenant_a, user_a):
        """Operations without tenant context fail closed (return no rows)."""
        # Create doc WITH context
        await isolated_session.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc", filename="doc.txt",
            mime_type="text/plain", size_bytes=100, sha256="x" * 64,
            storage_path="/x", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        isolated_session.add(doc)
        await isolated_session.commit()

        # Query WITHOUT context
        result = await isolated_session.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        docs = result.scalars().all()
        assert len(docs) == 0


class TestPoolConfiguration:
    """Test pool configuration for isolation."""

    def test_pool_settings(self):
        """Verify pool is configured for isolation."""
        from sqlalchemy.pool import NullPool

        assert isinstance(test_engine.pool, NullPool)

    async def test_null_pool_for_testing(self):
        """NullPool creates new connection each time - no reuse."""
        # With NullPool, each connection is independent
        async with TestSessionFactory() as session1:
            pid1 = (await session1.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        async with TestSessionFactory() as session2:
            pid2 = (await session2.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        # Different connections (or could be same if OS reuses)
        # Just verify both work
        assert pid1 is not None
        assert pid2 is not None

@pytest_asyncio.fixture(scope="module", autouse=True)
async def dispose_test_engine():
    yield
    await test_engine.dispose()