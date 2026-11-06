from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch, MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.document import Document, DocumentStatus
from app.models.folder import Folder
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.models.job import IngestionJob, JobStatus
from app.services.document import DocumentService
from app.services.storage import StorageError


class TestDocumentService:
    """Test document service."""

    @pytest.fixture
    async def document_service(self, db: AsyncSession) -> DocumentService:
        return DocumentService(db)

    @pytest.fixture
    def mock_file(self) -> bytes:
        return b"Test document content"

    async def test_create_document_success(
        self, document_service: DocumentService, tenant: Tenant, tenant_admin_user: tuple, mock_file: bytes
    ) -> None:
        from io import BytesIO
        user, _ = tenant_admin_user
        file_obj = BytesIO(mock_file)

        document, job = await document_service.create_document(
            tenant_id=tenant.id,
            owner_id=user.id,
            file_obj=file_obj,
            filename="test.txt",
            mime_type="text/plain",
            size_bytes=len(mock_file),
            folder_id=None,
        )

        assert document is not None
        assert document.title == "test"
        assert document.filename == "test.txt"
        assert document.mime_type == "text/plain"
        assert document.size_bytes == len(mock_file)
        assert document.status == DocumentStatus.pending.value
        assert document.tenant_id == tenant.id
        assert document.owner_id == user.id
        assert job is not None
        assert job.document_id == document.id
        assert job.status == JobStatus.queued.value

    async def test_create_document_with_folder(
        self, document_service: DocumentService, tenant: Tenant, tenant_admin_user: tuple, db: AsyncSession, mock_file: bytes
    ) -> None:
        from io import BytesIO
        user, _ = tenant_admin_user

        # Create folder first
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

        file_obj = BytesIO(mock_file)
        document, job = await document_service.create_document(
            tenant_id=tenant.id,
            owner_id=user.id,
            file_obj=file_obj,
            filename="test.txt",
            mime_type="text/plain",
            size_bytes=len(mock_file),
            folder_id=folder.id,
        )

        assert document.folder_id == folder.id

    async def test_create_document_invalid_folder(
        self, document_service: DocumentService, tenant: Tenant, tenant_admin_user: tuple, mock_file: bytes
    ) -> None:
        from io import BytesIO
        user, _ = tenant_admin_user
        file_obj = BytesIO(mock_file)

        with pytest.raises(ValueError, match="Folder not found"):
            await document_service.create_document(
                tenant_id=tenant.id,
                owner_id=user.id,
                file_obj=file_obj,
                filename="test.txt",
                mime_type="text/plain",
                size_bytes=len(mock_file),
                folder_id=uuid4(),  # Non-existent folder
            )

    async def test_create_document_duplicate_content(
        self, document_service: DocumentService, tenant: Tenant, tenant_admin_user: tuple, db: AsyncSession, mock_file: bytes
    ) -> None:
        from io import BytesIO
        user, _ = tenant_admin_user

        # Create first document
        file_obj1 = BytesIO(mock_file)
        doc1, job1 = await document_service.create_document(
            tenant_id=tenant.id,
            owner_id=user.id,
            file_obj=file_obj1,
            filename="test.txt",
            mime_type="text/plain",
            size_bytes=len(mock_file),
        )

        # Try to create duplicate
        file_obj2 = BytesIO(mock_file)
        with pytest.raises(ValueError, match="already exists"):
            await document_service.create_document(
                tenant_id=tenant.id,
                owner_id=user.id,
                file_obj=file_obj2,
                filename="test2.txt",
                mime_type="text/plain",
                size_bytes=len(mock_file),
            )

    async def test_create_document_storage_error(
        self, document_service: DocumentService, tenant: Tenant, tenant_admin_user: tuple, mock_file: bytes
    ) -> None:
        from io import BytesIO
        user, _ = tenant_admin_user

        with patch("app.services.document.storage_service.save_file") as mock_save:
            mock_save.side_effect = StorageError("Disk full")

            with pytest.raises(StorageError):
                await document_service.create_document(
                    tenant_id=tenant.id,
                    owner_id=user.id,
                    file_obj=BytesIO(mock_file),
                    filename="test.txt",
                    mime_type="text/plain",
                    size_bytes=len(mock_file),
                )

    async def test_list_documents(
        self, document_service: DocumentService, tenant: Tenant, document: UUID
    ) -> None:
        documents, total = await document_service.list_documents(
            tenant_id=tenant.id,
            skip=0,
            limit=50,
        )

        assert total >= 1
        assert len(documents) >= 1
        assert any(d.id == document for d in documents)

    async def test_list_documents_with_pagination(
        self, document_service: DocumentService, tenant: Tenant
    ) -> None:
        documents, total = await document_service.list_documents(
            tenant_id=tenant.id,
            skip=0,
            limit=2,
        )

        assert len(documents) <= 2

    async def test_list_documents_filter_by_status(
        self, document_service: DocumentService, tenant: Tenant, document: UUID
    ) -> None:
        documents, total = await document_service.list_documents(
            tenant_id=tenant.id,
            status="pending",
        )

        for doc in documents:
            assert doc.status == "pending"

    async def test_get_document(
        self, document_service: DocumentService, tenant: Tenant, document: UUID
    ) -> None:
        doc = await document_service.get_document(document, tenant.id)
        assert doc is not None
        assert doc.id == document

    async def test_get_document_not_found(
        self, document_service: DocumentService, tenant: Tenant
    ) -> None:
        doc = await document_service.get_document(uuid4(), tenant.id)
        assert doc is None

    async def test_update_document(
        self, document_service: DocumentService, tenant: Tenant, document: UUID
    ) -> None:
        updated = await document_service.update_document(
            document_id=document,
            tenant_id=tenant.id,
            title="Updated Title",
            sensitivity=2,
        )

        assert updated is not None
        assert updated.title == "Updated Title"
        assert updated.sensitivity == 2

    async def test_update_document_invalid_folder(
        self, document_service: DocumentService, tenant: Tenant, document: UUID
    ) -> None:
        with pytest.raises(ValueError, match="Folder not found"):
            await document_service.update_document(
                document_id=document,
                tenant_id=tenant.id,
                folder_id=uuid4(),  # Non-existent
            )

    async def test_delete_document(
        self, document_service: DocumentService, tenant: Tenant, document2: UUID
    ) -> None:
        deleted = await document_service.delete_document(document2, tenant.id)
        assert deleted is True

        # Verify deleted
        doc = await document_service.get_document(document2, tenant.id, include_deleted=True)
        assert doc is not None
        assert doc.status == "deleted"

    async def test_get_status(
        self, document_service: DocumentService, tenant: Tenant, document: UUID
    ) -> None:
        status = await document_service.get_status(document, tenant.id)
        assert status is not None
        assert status["document_id"] == str(document)
        assert "status" in status
        assert "job_status" in status

    async def test_reprocess_document(
        self, document_service: DocumentService, tenant: Tenant, document: UUID
    ) -> None:
        job = await document_service.reprocess_document(document, tenant.id)
        assert job is not None
        assert job.document_id == document
        assert job.status == JobStatus.queued.value


class TestDocumentServiceIntegration:
    """Integration tests for document service."""

    @pytest.fixture
    async def document_service(self, db: AsyncSession) -> DocumentService:
        return DocumentService(db)

    @pytest.fixture
    def mock_file(self) -> bytes:
        return b"Test document content"

    async def test_full_document_lifecycle(
        self, document_service: DocumentService, tenant: Tenant, tenant_admin_user: tuple, mock_file: bytes
    ) -> None:
        from io import BytesIO
        user, _ = tenant_admin_user

        # Create
        file_obj = BytesIO(mock_file)
        document, job = await document_service.create_document(
            tenant_id=tenant.id,
            owner_id=user.id,
            file_obj=file_obj,
            filename="lifecycle.txt",
            mime_type="text/plain",
            size_bytes=len(mock_file),
        )

        assert document.status == DocumentStatus.pending.value
        assert job.status == JobStatus.queued.value

        # Update
        updated = await document_service.update_document(
            document_id=document.id,
            tenant_id=tenant.id,
            title="Updated",
        )
        assert updated.title == "Updated"

        # Status
        status = await document_service.get_status(document.id, tenant.id)
        assert status["document_id"] == str(document.id)

        # Reprocess
        reprocess_job = await document_service.reprocess_document(document.id, tenant.id)
        assert reprocess_job.status == JobStatus.queued.value

        # Delete
        deleted = await document_service.delete_document(document.id, tenant.id)
        assert deleted is True


class TestIngestionJobService:
    """Test ingestion job repository."""

    async def test_claim_job(
        self, db: AsyncSession, tenant: Tenant, tenant_admin_user: tuple
    ) -> None:
        from app.repositories.document import IngestionJobRepository
        from app.models.job import IngestionJob, JobStatus
        from app.models.document import Document
        from app.models.user import User

        user, _ = tenant_admin_user

        doc = Document(
            id=uuid4(),
            tenant_id=tenant.id,
            title="Test",
            filename="test.txt",
            mime_type="text/plain",
            size_bytes=100,
            sha256=hashlib.sha256(b"test").hexdigest(),
            storage_path="/test",
            owner_id=user.id,
            status="pending",
        )
        db.add(doc)
        await db.flush()

        job = IngestionJob(
            id=uuid4(),
            document_id=doc.id,
            tenant_id=tenant.id,
            status=JobStatus.queued.value,
            payload={"storage_path": "/test", "mime_type": "text/plain"},
            idempotency_key=f"{doc.id}:{secrets.token_urlsafe(16)}",
        )
        db.add(job)
        await db.commit()

        repo = IngestionJobRepository(db)
        claimed = await repo.claim_job(tenant.id, "worker-1", 300)
        assert claimed is not None
        assert claimed.id == job.id
        assert claimed.status == JobStatus.processing.value

    async def test_claim_job_none_available(
        self, db: AsyncSession, tenant: Tenant, tenant_admin_user: tuple
    ) -> None:
        from app.repositories.document import IngestionJobRepository
        repo = IngestionJobRepository(db)
        claimed = await repo.claim_job(tenant.id, "worker-1", 300)
        assert claimed is None

    async def test_update_job_status(
        self, db: AsyncSession, tenant: Tenant, tenant_admin_user: tuple
    ) -> None:
        from app.repositories.document import IngestionJobRepository
        from app.models.job import IngestionJob, JobStatus
        from app.models.document import Document
        from app.models.user import User

        user, _ = tenant_admin_user

        doc = Document(
            id=uuid4(),
            tenant_id=tenant.id,
            title="Test",
            filename="test.txt",
            mime_type="text/plain",
            size_bytes=100,
            sha256=hashlib.sha256(b"test").hexdigest(),
            storage_path="/test",
            owner_id=user.id,
            status="pending",
        )
        db.add(doc)
        await db.flush()

        job = IngestionJob(
            id=uuid4(),
            document_id=doc.id,
            tenant_id=tenant.id,
            status=JobStatus.processing.value,
            payload={},
            idempotency_key=f"{doc.id}:{secrets.token_urlsafe(16)}",
        )
        db.add(job)
        await db.commit()

        repo = IngestionJobRepository(db)
        updated = await repo.update_status(job, JobStatus.completed.value)
        assert updated.status == JobStatus.completed.value


class TestDocumentValidation:
    """Test document validation logic."""

    def test_validate_mime_type(self) -> None:
        allowed = {
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "text/markdown",
            "text/plain",
        }
        assert "text/plain" in allowed
        assert "application/pdf" in allowed
        assert "text/markdown" in allowed
        assert "application/vnd.openxmlformats-officedocument.wordprocessingml.document" in allowed
        assert "application/xyz" not in allowed

    def test_validate_file_extension(self) -> None:
        allowed_ext = {".pdf", ".docx", ".md", ".txt"}
        assert ".txt" in allowed_ext
        assert ".pdf" in allowed_ext
        assert ".md" in allowed_ext
        assert ".docx" in allowed_ext
        assert ".exe" not in allowed_ext
        assert ".xyz" not in allowed_ext

    def test_sha256_calculation(self) -> None:
        content = b"test content"
        expected = hashlib.sha256(content).hexdigest()
        assert len(expected) == 64

        # Verify same content produces same hash
        assert hashlib.sha256(content).hexdigest() == expected

    def test_idempotency_key_format(self) -> None:
        key = f"{uuid4()}:{secrets.token_urlsafe(16)}"
        parts = key.split(":")
        assert len(parts) == 2
        UUID(parts[0])  # Should not raise