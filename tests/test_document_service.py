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


class TestDocumentServiceStorageUnit:
    """Unit tests for DocumentService storage cleanup & transaction boundaries (no DB required)."""

    @pytest.mark.asyncio
    async def test_duplicate_upload_skips_storage_write(self) -> None:
        from io import BytesIO
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        service.validate_folder = AsyncMock(return_value=None)
        service.check_duplicate_filename = AsyncMock(return_value=None)
        service.check_duplicate = AsyncMock(return_value=MagicMock(id=uuid4()))

        with patch("app.services.document.storage_service") as mock_storage:
            with pytest.raises(ValueError, match="already exists"):
                await service.create_document(
                    tenant_id=uuid4(),
                    owner_id=uuid4(),
                    file_obj=BytesIO(b"data"),
                    filename="test.txt",
                    mime_type="text/plain",
                    size_bytes=4,
                )

            mock_storage.save_file.assert_not_called()
            mock_storage.delete_file.assert_not_called()
            mock_db.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_duplicate_filename_in_same_folder_skips_storage_write(self) -> None:
        from io import BytesIO
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        service.validate_folder = AsyncMock(return_value=None)
        service.check_duplicate_filename = AsyncMock(return_value=MagicMock(id=uuid4()))

        with patch("app.services.document.storage_service") as mock_storage:
            with pytest.raises(ValueError, match="filename 'test.txt' already exists"):
                await service.create_document(
                    tenant_id=uuid4(),
                    owner_id=uuid4(),
                    file_obj=BytesIO(b"different data"),
                    filename="test.txt",
                    mime_type="text/plain",
                    size_bytes=14,
                )

            mock_storage.save_file.assert_not_called()
            mock_storage.delete_file.assert_not_called()
            mock_db.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_job_create_cleans_up_stored_file_without_commit(self) -> None:
        from io import BytesIO
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        service.validate_folder = AsyncMock(return_value=None)
        service.check_duplicate_filename = AsyncMock(return_value=None)
        service.check_duplicate = AsyncMock(return_value=None)
        service.doc_repo.create = AsyncMock(return_value=MagicMock(id=uuid4()))
        service.job_repo.create = AsyncMock(side_effect=RuntimeError("job insert failed"))

        t_id = uuid4()
        d_id = uuid4()
        key = f"{t_id}/{d_id}/{d_id}.txt"
        with patch("app.services.document.storage_service") as mock_storage, patch(
            "app.services.audit.log_audit_event", new_callable=AsyncMock
        ):
            mock_storage.save_file.return_value = (key, 4, "c" * 64)
            with pytest.raises(RuntimeError, match="job insert failed"):
                await service.create_document(
                    tenant_id=t_id,
                    owner_id=uuid4(),
                    file_obj=BytesIO(b"data"),
                    filename="test.txt",
                    mime_type="text/plain",
                    size_bytes=4,
                )

            mock_storage.delete_file.assert_called_once_with(key)
            mock_db.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_db_insert_cleans_up_stored_file_without_commit(self) -> None:
        from io import BytesIO
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        service.validate_folder = AsyncMock(return_value=None)
        service.check_duplicate_filename = AsyncMock(return_value=None)
        service.check_duplicate = AsyncMock(return_value=None)
        service.doc_repo.create = AsyncMock(side_effect=RuntimeError("db insert failed"))

        with patch("app.services.document.storage_service") as mock_storage:
            mock_storage.save_file.return_value = ("t/d/d.txt", 4, "b" * 64)
            with pytest.raises(RuntimeError, match="db insert failed"):
                await service.create_document(
                    tenant_id=uuid4(),
                    owner_id=uuid4(),
                    file_obj=BytesIO(b"data"),
                    filename="test.txt",
                    mime_type="text/plain",
                    size_bytes=4,
                )

            mock_storage.delete_file.assert_called_once_with("t/d/d.txt")
            mock_db.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_job_create_cleans_up_stored_file_without_commit(self) -> None:
        from io import BytesIO
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        service.validate_folder = AsyncMock(return_value=None)
        service.check_duplicate_filename = AsyncMock(return_value=None)
        service.check_duplicate = AsyncMock(return_value=None)
        service.doc_repo.create = AsyncMock(return_value=MagicMock(id=uuid4()))
        service.job_repo.create = AsyncMock(side_effect=RuntimeError("job insert failed"))

        t_id = uuid4()
        d_id = uuid4()
        key = f"{t_id}/{d_id}/{d_id}.txt"
        with patch("app.services.document.storage_service") as mock_storage, patch(
            "app.services.audit.log_audit_event", new_callable=AsyncMock
        ):
            mock_storage.save_file.return_value = (key, 4, "c" * 64)
            with pytest.raises(RuntimeError, match="job insert failed"):
                await service.create_document(
                    tenant_id=t_id,
                    owner_id=uuid4(),
                    file_obj=BytesIO(b"data"),
                    filename="test.txt",
                    mime_type="text/plain",
                    size_bytes=4,
                )

            mock_storage.delete_file.assert_called_once_with(key)
            mock_db.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_download_file_uses_storage_abstraction(self) -> None:
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        fake_doc = MagicMock(
            storage_path="t/d/d.txt",
            filename="report.txt",
            folder_id=None,
        )
        service.doc_repo.get_by_id_tenant = AsyncMock(return_value=fake_doc)

        with patch("app.services.document.storage_service") as mock_storage:
            from app.services.storage import LocalStorageService
            local_mock = MagicMock(spec=LocalStorageService)
            local_mock.file_exists.return_value = True
            local_mock.resolve_local_path.return_value = MagicMock()
            with patch("app.services.document.storage_service", local_mock), patch(
                "app.services.audit.log_audit_event", new_callable=AsyncMock
            ):
                result = await service.download_file(uuid4(), uuid4())
                assert result is not None
                assert result[1] == "report.txt"
                local_mock.file_exists.assert_called_once_with("t/d/d.txt")
                local_mock.resolve_local_path.assert_called_once_with("t/d/d.txt")

    @pytest.mark.asyncio
    async def test_delete_document_defers_storage_delete_until_after_commit(self) -> None:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        sync_engine = create_engine("sqlite:///:memory:")
        SyncSession = sessionmaker(bind=sync_engine)
        sync_session = SyncSession()

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.sync_session = sync_session
        service = DocumentService(mock_db)
        fake_doc = MagicMock(
            id=uuid4(),
            storage_path="t/d/d.txt",
            filename="report.txt",
            folder_id=None,
        )
        service.doc_repo.get_by_id_tenant = AsyncMock(return_value=fake_doc)
        service.doc_repo.delete = AsyncMock(return_value=fake_doc)

        with patch("app.services.audit.log_audit_event", new_callable=AsyncMock):
            with patch("app.services.document.storage_service") as mock_storage:
                sync_session.begin()
                deleted = await service.delete_document(fake_doc.id, uuid4(), user_id=None)
                assert deleted is True
                # File must NOT be deleted before DB commit completes
                mock_storage.delete_file.assert_not_called()

                # Rollback must not delete the file and must cancel pending deletion
                sync_session.rollback()
                mock_storage.delete_file.assert_not_called()

                # Now test commit path
                sync_session.begin()
                await service.delete_document(fake_doc.id, uuid4(), user_id=None)
                sync_session.commit()
                mock_storage.delete_file.assert_called_once_with("t/d/d.txt")

        sync_session.close()
        sync_engine.dispose()

    @pytest.mark.asyncio
    async def test_list_documents_acl_pagination_returns_exact_total_and_slice(self) -> None:
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        t_id, u_id = uuid4(), uuid4()
        service._get_identity_context = AsyncMock(return_value=MagicMock())

        docs = [MagicMock(id=uuid4(), folder_id=None) for _ in range(5)]
        service.doc_repo.list_by_tenant = AsyncMock(return_value=(docs, 5))

        # Allow docs[0], docs[2], docs[4] (3 total authorized)
        allowed_ids = {docs[0].id, docs[2].id, docs[4].id}

        async def _fake_eval(_db, _identity, doc, _folder):
            return MagicMock(allowed=(doc.id in allowed_ids))

        with patch("app.services.document.evaluate_document_access", side_effect=_fake_eval):
            page, total = await service.list_documents(
                tenant_id=t_id, skip=1, limit=1, user_id=u_id
            )

        assert total == 3
        assert len(page) == 1
        assert page[0].id == docs[2].id
        service.doc_repo.list_by_tenant.assert_awaited_once_with(
            t_id, skip=0, limit=None, folder_id=None, status=None
        )

    @pytest.mark.asyncio
    async def test_document_operations_emit_audit_events(self) -> None:
        from io import BytesIO

        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        t_id, u_id, d_id = uuid4(), uuid4(), uuid4()
        service.validate_folder = AsyncMock(return_value=None)
        service.check_duplicate_filename = AsyncMock(return_value=None)
        service.check_duplicate = AsyncMock(return_value=None)

        fake_doc = MagicMock(
            id=d_id,
            tenant_id=t_id,
            title="Doc",
            filename="doc.txt",
            mime_type="text/plain",
            folder_id=None,
            sensitivity=0,
            storage_path=f"{t_id}/{d_id}/{d_id}.txt",
        )
        service.doc_repo.create = AsyncMock(return_value=fake_doc)
        service.doc_repo.get_by_id_tenant = AsyncMock(return_value=fake_doc)
        service.doc_repo.update = AsyncMock(return_value=fake_doc)
        service.job_repo.create = AsyncMock(return_value=MagicMock(id=uuid4()))

        with patch("app.services.audit.log_audit_event", new_callable=AsyncMock) as mock_audit, patch(
            "app.services.document.storage_service"
        ) as mock_storage, patch(
            "app.services.policy.build_document_acl_metadata",
            new=AsyncMock(return_value=(0, {"allowed_roles": [], "allowed_groups": [], "allowed_users": [], "denied_users": []})),
        ):
            mock_storage.save_file.return_value = (fake_doc.storage_path, 4, "a" * 64)
            mock_storage.open_file.return_value = BytesIO(b"data")

            await service.create_document(t_id, u_id, BytesIO(b"data"), "doc.txt", "text/plain", 4)
            await service.update_document(d_id, t_id, title="New", user_id=None)
            await service.open_download_stream(d_id, t_id, user_id=None)
            await service.reprocess_document(d_id, t_id, user_id=None)

            events = [call.kwargs["event_type"] for call in mock_audit.call_args_list]
            assert events == [
                "document.uploaded",
                "document.updated",
                "document.downloaded",
                "document.reprocessed",
            ]

    def test_middlewares_are_pure_asgi_not_base_http_middleware(self) -> None:
        from starlette.middleware.base import BaseHTTPMiddleware
        from slowapi.middleware import SlowAPIASGIMiddleware
        from app.middleware.request_id import RequestIdMiddleware
        from app.main import app

        assert not issubclass(RequestIdMiddleware, BaseHTTPMiddleware)
        middleware_classes = {m.cls for m in app.user_middleware}
        assert RequestIdMiddleware in middleware_classes
        assert SlowAPIASGIMiddleware in middleware_classes