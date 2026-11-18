from __future__ import annotations

import asyncio
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models.chunk import Chunk
from app.models.document import Document, DocumentStatus
from app.models.folder import Folder
from app.models.group import Group
from app.models.invite import Invite
from app.models.job import IngestionJob
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User, RefreshToken
from app.core.security import hash_password

# Get test database URL from environment
TEST_DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+asyncpg://rag_test:test_pass@192.168.2.231:5432/multi_tenant_rag")

# Create test engine for rag_test user
test_engine = create_async_engine(
    TEST_DATABASE_URL, 
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)
TestSessionFactory = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def db():
    """Create a test database session with transaction rollback."""
    async with test_engine.connect() as conn:
        transaction = await conn.begin()
        async with TestSessionFactory(bind=conn) as session:
            try:
                yield session
            finally:
                await session.close()
                await transaction.rollback()


async def _create_tenant(db, name: str):
    tenant = Tenant(id=uuid4(), name=name, slug=f"{name.lower().replace(' ', '-')}-{uuid4().hex[:8]}", status="active")
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)
    return tenant


async def _create_user(db, tenant, email_prefix: str):
    user = User(id=uuid4(), email=f"{email_prefix}-{uuid4().hex[:8]}@example.com", password_hash=hash_password("Pass@123"), is_active=True)
    db.add(user)
    await db.flush()
    member = TenantMember(id=uuid4(), tenant_id=tenant.id, user_id=user.id, role=MemberRole.member, clearance=1, status=MemberStatus.active)
    db.add(member)
    await db.commit()
    await db.refresh(user)
    return user


class TestRLSTenantIsolation:
    """Test RLS tenant isolation - core functionality."""

    async def test_with_context_sees_own_data(self, db):
        """With tenant context set, user sees their tenant's data."""
        tenant_a = await _create_tenant(db, "Tenant A")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))

        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc A", filename="a.txt",
            mime_type="text/plain", size_bytes=100, sha256="a" * 64,
            storage_path="/a", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        result = await db.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        docs = result.scalars().all()
        assert len(docs) == 1
        assert docs[0].title == "Doc A"

    async def test_without_context_sees_nothing(self, db):
        """Without tenant context, user sees nothing (fail closed)."""
        tenant_a = await _create_tenant(db, "Tenant A")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))

        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc A", filename="a.txt",
            mime_type="text/plain", size_bytes=100, sha256="a" * 64,
            storage_path="/a", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.commit()

        # NO context set
        result = await db.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        docs = result.scalars().all()
        assert len(docs) == 0

    async def test_cross_tenant_query_returns_nothing(self, db):
        """Querying tenant B's data with tenant A's context returns nothing."""
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_b = await _create_user(db, tenant_b, "userb")

        # Create doc as tenant B
        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_b.id, title="Doc B", filename="b.txt",
            mime_type="text/plain", size_bytes=100, sha256="b" * 64,
            storage_path="/b", sensitivity=0, owner_id=user_b.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.commit()

        # Query with tenant A context
        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        result = await db.execute(select(Document).where(Document.tenant_id == tenant_b.id))
        docs = result.scalars().all()
        assert len(docs) == 0

    async def test_insert_wrong_tenant_fails(self, db):
        """INSERT with tenant_id != context fails due to RLS WITH CHECK."""
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))

        doc = Document(
            id=uuid4(), tenant_id=tenant_b.id, title="Bad Doc", filename="bad.txt",
            mime_type="text/plain", size_bytes=100, sha256="c" * 64,
            storage_path="/c", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        with pytest.raises(Exception) as exc_info:
            await db.commit()
        # Should fail due to RLS WITH CHECK or FK
        assert "violates row-level security policy" in str(exc_info.value).lower() or \
               "foreign key constraint" in str(exc_info.value).lower()

    async def test_update_cannot_change_tenant(self, db):
        """UPDATE cannot change tenant_id to another tenant."""
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc A", filename="a.txt",
            mime_type="text/plain", size_bytes=100, sha256="a" * 64,
            storage_path="/a", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc.tenant_id = tenant_b.id
        with pytest.raises(Exception) as exc_info:
            await db.commit()
        assert "violates row-level security policy" in str(exc_info.value).lower()


class TestRLSCrossTableIsolation:
    """Test RLS isolation across all tenant-owned tables."""

    async def test_folders_isolated(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        folder = Folder(id=uuid4(), tenant_id=tenant_a.id, name="F", path="/f", sensitivity=0, created_by=user_a.id)
        db.add(folder)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        result = await db.execute(select(Folder).where(Folder.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0

    async def test_groups_isolated(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        group = Group(id=uuid4(), tenant_id=tenant_a.id, name="G")
        db.add(group)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        result = await db.execute(select(Group).where(Group.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0

    async def test_chunks_isolated(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="D", filename="d.txt",
            mime_type="text/plain", size_bytes=100, sha256="d" * 64,
            storage_path="/d", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.flush()

        chunk = Chunk(id=uuid4(), document_id=doc.id, tenant_id=tenant_a.id, chunk_index=0,
                      content="c", content_hash="h", embedding=[0.1]*2560, sensitivity=0)
        db.add(chunk)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        result = await db.execute(select(Chunk).where(Chunk.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0

    async def test_invites_isolated(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        invite = Invite(id=uuid4(), tenant_id=tenant_a.id, token_hash="h",
                        expires_at=asyncio.get_event_loop().time()+3600, created_by=user_a.id, role="member")
        db.add(invite)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        result = await db.execute(select(Invite).where(Invite.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0

    async def test_ingestion_jobs_isolated(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="D", filename="d.txt",
            mime_type="text/plain", size_bytes=100, sha256="d" * 64,
            storage_path="/d", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.flush()

        job = IngestionJob(id=uuid4(), document_id=doc.id, tenant_id=tenant_a.id,
                           status="queued", payload={}, idempotency_key=f"{doc.id}:test")
        db.add(job)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        result = await db.execute(select(IngestionJob).where(IngestionJob.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0

    async def test_refresh_tokens_isolated(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        tenant_b = await _create_tenant(db, "Tenant B")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        token = RefreshToken(id=uuid4(), user_id=user_a.id, tenant_id=tenant_a.id,
                             token_hash="h", family_id=uuid4(),
                             expires_at=asyncio.get_event_loop().time()+3600)
        db.add(token)
        await db.commit()

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_b.id}'"))
        result = await db.execute(select(RefreshToken).where(RefreshToken.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0


class TestRLSContextLifecycle:
    """Test tenant context lifecycle - cleared on commit/rollback."""

    async def test_context_cleared_after_commit(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc", filename="doc.txt",
            mime_type="text/plain", size_bytes=100, sha256="x" * 64,
            storage_path="/x", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.commit()

        # Context cleared - no rows
        result = await db.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0

    async def test_context_cleared_after_rollback(self, db):
        tenant_a = await _create_tenant(db, "Tenant A")
        user_a = await _create_user(db, tenant_a, "usera")

        await db.execute(text(f"SET LOCAL app.tenant_id = '{tenant_a.id}'"))
        doc = Document(
            id=uuid4(), tenant_id=tenant_a.id, title="Doc", filename="doc.txt",
            mime_type="text/plain", size_bytes=100, sha256="x" * 64,
            storage_path="/x", sensitivity=0, owner_id=user_a.id,
            status=DocumentStatus.ready.value,
        )
        db.add(doc)
        await db.rollback()

        # Context cleared - no rows
        result = await db.execute(select(Document).where(Document.tenant_id == tenant_a.id))
        assert len(result.scalars().all()) == 0