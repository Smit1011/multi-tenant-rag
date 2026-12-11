from __future__ import annotations

import hashlib
import tempfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.main import app
from app.services.document import DocumentService
from app.services.storage import (
    ClientError,
    LocalStorageBackend,
    R2StorageBackend,
    StorageError,
    get_storage_backend,
)
from app.workers.ingestion_worker import prepare_document_for_rag, process_job
from scripts.migrate_local_to_r2 import migrate_local_documents


def _not_found_error() -> ClientError:
    return ClientError(
        {"Error": {"Code": "404", "Message": "Not Found"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
        "HeadObject",
    )


def _server_error() -> ClientError:
    return ClientError(
        {"Error": {"Code": "InternalError", "Message": "R2 error"}, "ResponseMetadata": {"HTTPStatusCode": 500}},
        "PutObject",
    )


class TestStorageConfigurationAndFactory:
    def test_local_mode_works_without_r2_credentials(self, tmp_path: Path) -> None:
        cfg = Settings(
            _env_file=None,
            storage_provider="local",
            storage_root=str(tmp_path),
        )
        cfg.validate_storage_settings()
        backend = get_storage_backend(cfg)
        assert isinstance(backend, LocalStorageBackend)

    def test_r2_mode_fails_clearly_when_credentials_missing(self) -> None:
        cfg = Settings(
            _env_file=None,
            storage_provider="r2",
            r2_account_id="",
            r2_access_key_id="",
            r2_secret_access_key="",
            r2_bucket_name="",
            r2_endpoint_url="",
        )
        with pytest.raises(ValueError, match="R2_ACCESS_KEY_ID.*R2_SECRET_ACCESS_KEY.*R2_BUCKET_NAME"):
            cfg.validate_storage_settings()

        with pytest.raises(StorageError, match="R2_ACCESS_KEY_ID"):
            get_storage_backend(cfg)

    def test_r2_endpoint_derived_from_account_id_and_secret_not_logged(self) -> None:
        secret = "super-secret-r2-key-value"
        cfg = Settings(
            _env_file=None,
            storage_provider="r2",
            r2_account_id="acct123",
            r2_access_key_id="access123",
            r2_secret_access_key=secret,
            r2_bucket_name="",
            r2_endpoint_url="",
        )
        assert cfg.resolved_r2_endpoint_url == "https://acct123.r2.cloudflarestorage.com"
        with pytest.raises(ValueError) as exc_info:
            cfg.validate_storage_settings()
        assert "R2_BUCKET_NAME" in str(exc_info.value)
        assert secret not in str(exc_info.value)

    def test_factory_selects_r2_with_mocked_boto3(self) -> None:
        cfg = Settings(
            _env_file=None,
            storage_provider="r2",
            r2_account_id="acct123",
            r2_access_key_id="access123",
            r2_secret_access_key="secret123",
            r2_bucket_name="multi-tenant-rag-documents",
        )
        fake_boto3 = MagicMock()
        fake_client = MagicMock()
        fake_boto3.client.return_value = fake_client

        with patch("app.services.storage.boto3", fake_boto3):
            backend = get_storage_backend(cfg)

        assert isinstance(backend, R2StorageBackend)
        assert backend.bucket_name == "multi-tenant-rag-documents"
        fake_boto3.client.assert_called_once()
        _, kwargs = fake_boto3.client.call_args
        assert kwargs["endpoint_url"] == "https://acct123.r2.cloudflarestorage.com"
        assert kwargs["region_name"] == "auto"


class TestR2StorageBackend:
    def _make_backend(self) -> tuple[R2StorageBackend, MagicMock]:
        client = MagicMock()
        cfg = Settings(_env_file=None, r2_bucket_name="multi-tenant-rag-documents")
        backend = R2StorageBackend(settings_obj=cfg, client=client)
        return backend, client

    def test_save_open_exists_and_delete_file(self) -> None:
        backend, client = self._make_backend()
        tenant_id = uuid4()
        doc_id = uuid4()
        payload = b"hello cloudflare r2"
        expected_key = f"{tenant_id}/{doc_id}/{doc_id}.txt"
        expected_sha = hashlib.sha256(payload).hexdigest()

        client.head_object.side_effect = _not_found_error()
        key, size, sha256 = backend.save_file(
            tenant_id, doc_id, BytesIO(payload), "notes.txt", "text/plain"
        )

        assert key == expected_key
        assert size == len(payload)
        assert sha256 == expected_sha
        client.put_object.assert_called_once()
        put_kwargs = client.put_object.call_args.kwargs
        assert put_kwargs["Bucket"] == "multi-tenant-rag-documents"
        assert put_kwargs["Key"] == expected_key
        assert put_kwargs["ContentType"] == "text/plain"
        assert put_kwargs["Metadata"] == {"sha256": expected_sha}

        client.head_object.side_effect = None
        client.head_object.return_value = {"ContentLength": len(payload)}
        assert backend.file_exists(expected_key) is True

        client.get_object.return_value = {"Body": BytesIO(payload)}
        with backend.open_file(expected_key) as stream:
            assert stream.read() == payload

        backend.delete_file(expected_key)
        client.delete_object.assert_called_once_with(
            Bucket="multi-tenant-rag-documents",
            Key=expected_key,
        )

    def test_save_rejects_existing_object_empty_oversized_and_invalid_type(self) -> None:
        backend, client = self._make_backend()
        t_id, d_id = uuid4(), uuid4()

        client.head_object.return_value = {"ContentLength": 10}
        with pytest.raises(StorageError, match="already exists"):
            backend.save_file(t_id, d_id, BytesIO(b"data"), "doc.txt", "text/plain")

        client.head_object.side_effect = _not_found_error()
        with pytest.raises(StorageError, match="Empty file not allowed"):
            backend.save_file(t_id, d_id, BytesIO(b""), "doc.txt", "text/plain")

        with pytest.raises(StorageError, match="Extension"):
            backend.save_file(t_id, d_id, BytesIO(b"bin"), "evil.exe", "application/octet-stream")

        with pytest.raises(StorageError, match="exceeds limit"):
            backend.save_file(t_id, d_id, BytesIO(b"x" * (25 * 1024 * 1024 + 1)), "big.txt", "text/plain")

    def test_open_missing_and_s3_errors(self) -> None:
        backend, client = self._make_backend()
        t_id, d_id = uuid4(), uuid4()
        key = f"{t_id}/{d_id}/{d_id}.txt"

        client.get_object.side_effect = _not_found_error()
        with pytest.raises(StorageError, match="not found"):
            backend.open_file(key)

        client.head_object.side_effect = _not_found_error()
        client.put_object.side_effect = _server_error()
        with pytest.raises(StorageError, match="Failed to upload"):
            backend.save_file(t_id, d_id, BytesIO(b"abc"), "doc.txt", "text/plain")

    def test_r2_rejects_invalid_and_traversal_keys(self) -> None:
        backend, _ = self._make_backend()
        for bad_key in ("", "../secret.txt", "/abs/path.txt", f"{uuid4()}/{uuid4()}/{uuid4()}.txt"):
            with pytest.raises(StorageError, match="Invalid storage key"):
                backend.file_exists(bad_key)
            with pytest.raises(StorageError, match="Invalid storage key"):
                backend.open_file(bad_key)
            with pytest.raises(StorageError, match="Invalid storage key"):
                backend.delete_file(bad_key)


class TestDocumentServiceAndAPIWithMockedR2:
    @pytest.mark.asyncio
    async def test_service_upload_stream_download_and_delete_with_r2(self) -> None:
        backend, client = TestR2StorageBackend()._make_backend()
        mock_db = AsyncMock(spec=AsyncSession)
        service = DocumentService(mock_db)
        service.validate_folder = AsyncMock(return_value=None)
        service.check_duplicate_filename = AsyncMock(return_value=None)
        service.check_duplicate = AsyncMock(return_value=None)

        created_docs = []

        async def _fake_create(**kwargs):
            doc = MagicMock(**kwargs)
            doc.id = kwargs["document_id"]
            created_docs.append(doc)
            return doc

        service.doc_repo.create = AsyncMock(side_effect=_fake_create)
        service.job_repo.create = AsyncMock(return_value=MagicMock(id=uuid4(), status="queued"))

        client.head_object.side_effect = _not_found_error()
        t_id, owner_id = uuid4(), uuid4()
        payload = b"%PDF-1.4 mocked r2"

        with patch("app.services.document.storage_service", backend), patch(
            "app.services.audit.log_audit_event", new_callable=AsyncMock
        ):
            doc, job = await service.create_document(
                tenant_id=t_id,
                owner_id=owner_id,
                file_obj=BytesIO(payload),
                filename="contract.pdf",
                mime_type="application/pdf",
                size_bytes=len(payload),
            )
            assert doc.storage_path == f"{t_id}/{doc.id}/{doc.id}.pdf"
            assert job.status == "queued"

            service.doc_repo.get_by_id_tenant = AsyncMock(return_value=doc)
            client.get_object.return_value = {"Body": BytesIO(payload)}
            stream_res = await service.open_download_stream(doc.id, t_id)
            assert stream_res is not None
            stream, fname = stream_res
            assert fname == "contract.pdf"
            assert stream.read() == payload

    @pytest.mark.asyncio
    async def test_download_endpoint_streams_and_enforces_auth(self) -> None:
        from app.api.deps import get_current_user, get_db

        mock_db = AsyncMock(spec=AsyncSession)
        t_id, u_id, d_id = uuid4(), uuid4(), uuid4()

        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: {
            "sub": str(u_id),
            "tenant_id": str(t_id),
            "roles": ["member"],
            "membership_status": "active",
        }
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                with patch("app.api.v1.documents.DocumentService") as mock_svc_cls:
                    mock_svc = mock_svc_cls.return_value
                    mock_svc.open_download_stream = AsyncMock(
                        return_value=(BytesIO(b"streamed-r2-bytes"), "policy.pdf")
                    )
                    resp = await client.get(f"/documents/{d_id}/download")
                    assert resp.status_code == 200
                    assert resp.content == b"streamed-r2-bytes"
                    assert 'filename="policy.pdf"' in resp.headers.get("content-disposition", "")

                    # Unauthorized/denied returns 404 without leaking storage internals
                    mock_svc.open_download_stream = AsyncMock(return_value=None)
                    resp_denied = await client.get(f"/documents/{d_id}/download")
                    assert resp_denied.status_code == 404
        finally:
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_download_stream_closes_body_on_completion_and_midstream_error(self) -> None:
        from app.api.deps import get_current_user, get_db

        class _SpyStream:
            def __init__(self, fail_second_read: bool = False) -> None:
                self._reads = 0
                self._fail = fail_second_read
                self.closed = False

            def read(self, _size: int = -1) -> bytes:
                self._reads += 1
                if self._reads == 1:
                    return b"chunk1-"
                if self._fail:
                    raise RuntimeError("mid-stream failure")
                return b""

            def close(self) -> None:
                self.closed = True

        mock_db = AsyncMock(spec=AsyncSession)
        t_id, u_id, d_id = uuid4(), uuid4(), uuid4()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: {
            "sub": str(u_id),
            "tenant_id": str(t_id),
            "roles": ["member"],
            "membership_status": "active",
        }
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                with patch("app.api.v1.documents.DocumentService") as mock_svc_cls:
                    mock_svc = mock_svc_cls.return_value

                    ok_stream = _SpyStream(fail_second_read=False)
                    mock_svc.open_download_stream = AsyncMock(return_value=(ok_stream, "ok.txt"))
                    resp = await client.get(f"/documents/{d_id}/download")
                    assert resp.status_code == 200
                    assert resp.content == b"chunk1-"
                    assert ok_stream.closed is True

                    err_stream = _SpyStream(fail_second_read=True)
                    mock_svc.open_download_stream = AsyncMock(return_value=(err_stream, "err.txt"))
                    with pytest.raises(RuntimeError, match="mid-stream failure"):
                        await client.get(f"/documents/{d_id}/download")
                    assert err_stream.closed is True
        finally:
            app.dependency_overrides.clear()


class TestWorkerWithLocalAndMockedR2:
    def test_prepare_document_for_rag_local_and_r2(self, tmp_path: Path) -> None:
        local = LocalStorageBackend(storage_root=str(tmp_path))
        t_id, d_id = uuid4(), uuid4()
        local_key, _, _ = local.save_file(t_id, d_id, BytesIO(b"local bytes"), "doc.txt", "text/plain")
        resolved, cleanup = prepare_document_for_rag(local_key, backend=local)
        assert cleanup is None
        assert Path(resolved).read_bytes() == b"local bytes"

        r2_backend, client = TestR2StorageBackend()._make_backend()
        client.get_object.return_value = {"Body": BytesIO(b"r2 bytes")}
        tmp_str, cleanup_path = prepare_document_for_rag(local_key, backend=r2_backend)
        assert cleanup_path is not None
        assert cleanup_path.exists()
        assert Path(tmp_str).read_bytes() == b"r2 bytes"
        cleanup_path.unlink(missing_ok=True)

    @pytest.mark.asyncio
    async def test_process_job_cleans_up_temp_file_on_success_and_retry(self) -> None:
        r2_backend, client = TestR2StorageBackend()._make_backend()
        t_id, d_id, j_id = uuid4(), uuid4(), uuid4()
        key = f"{t_id}/{d_id}/{d_id}.txt"
        client.get_object.return_value = {"Body": BytesIO(b"r2 worker payload")}

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.in_transaction = MagicMock(return_value=True)
        fake_doc = SimpleNamespace(
            id=d_id, tenant_id=t_id, deleted_at=None, acl_version=1, status="pending"
        )
        fake_job = SimpleNamespace(
            id=j_id,
            document_id=d_id,
            tenant_id=t_id,
            attempts=1,
            max_attempts=3,
            payload={"storage_path": key, "mime_type": "text/plain", "sensitivity": 0, "acl_source": {}},
        )
        mock_db.get = AsyncMock(return_value=fake_doc)

        observed_paths: list[Path] = []

        async def _failing_rag(**kwargs):
            p = Path(kwargs["storage_path"])
            observed_paths.append(p)
            assert p.exists()
            raise RuntimeError("transient rag error")

        with patch("app.workers.ingestion_worker.storage_service", r2_backend):
            with patch("app.workers.ingestion_worker.IngestionJobRepository") as mock_repo_cls:
                mock_repo = mock_repo_cls.return_value
                mock_repo.get_by_id_tenant = AsyncMock(return_value=fake_job)
                mock_repo.update_status = AsyncMock()
                with patch(
                    "app.workers.ingestion_worker.build_document_acl_metadata",
                    new=AsyncMock(return_value=(0, {"allowed_roles": [], "allowed_groups": [], "allowed_users": [], "denied_users": []})),
                ):
                    with patch("app.workers.ingestion_worker.call_rag_handler", side_effect=_failing_rag):
                        await process_job(mock_db, j_id, tenant_id=t_id)

        assert len(observed_paths) == 1
        assert not observed_paths[0].exists()

    @pytest.mark.asyncio
    async def test_process_job_cleans_up_temp_file_on_success(self) -> None:
        r2_backend, client = TestR2StorageBackend()._make_backend()
        t_id, d_id, j_id = uuid4(), uuid4(), uuid4()
        key = f"{t_id}/{d_id}/{d_id}.txt"
        client.get_object.return_value = {"Body": BytesIO(b"r2 success payload")}

        mock_db = AsyncMock(spec=AsyncSession)
        mock_db.in_transaction = MagicMock(return_value=True)
        fake_doc = SimpleNamespace(
            id=d_id, tenant_id=t_id, deleted_at=None, acl_version=1, status="pending"
        )
        fake_job = SimpleNamespace(
            id=j_id,
            document_id=d_id,
            tenant_id=t_id,
            attempts=1,
            max_attempts=3,
            payload={"storage_path": key, "mime_type": "text/plain", "sensitivity": 0, "acl_source": {}},
        )
        mock_db.get = AsyncMock(return_value=fake_doc)

        observed_paths: list[Path] = []

        async def _succeeding_rag(**kwargs):
            p = Path(kwargs["storage_path"])
            observed_paths.append(p)
            assert p.exists()
            assert p.read_bytes() == b"r2 success payload"
            return {"chunks": [], "embedding_model": "Qwen3-Embedding-4B"}

        with patch("app.workers.ingestion_worker.storage_service", r2_backend):
            with patch("app.workers.ingestion_worker.IngestionJobRepository") as mock_repo_cls:
                mock_repo = mock_repo_cls.return_value
                mock_repo.get_by_id_tenant = AsyncMock(return_value=fake_job)
                mock_repo.update_status = AsyncMock()
                with patch(
                    "app.workers.ingestion_worker.build_document_acl_metadata",
                    new=AsyncMock(return_value=(0, {"allowed_roles": [], "allowed_groups": [], "allowed_users": [], "denied_users": []})),
                ):
                    with patch("app.workers.ingestion_worker.persist_chunks", new=AsyncMock()):
                        with patch("app.workers.ingestion_worker.call_rag_handler", side_effect=_succeeding_rag):
                            await process_job(mock_db, j_id, tenant_id=t_id)

        assert len(observed_paths) == 1
        assert not observed_paths[0].exists()


class TestMigrationUtility:
    def test_dry_run_and_idempotent_execute_preserves_local_files(self, tmp_path: Path) -> None:
        local = LocalStorageBackend(storage_root=str(tmp_path))
        t_id, d_id = uuid4(), uuid4()
        content = b"migrate me safely"
        key, _, _ = local.save_file(t_id, d_id, BytesIO(content), "doc.txt", "text/plain")

        r2_backend, client = TestR2StorageBackend()._make_backend()
        client.head_object.side_effect = _not_found_error()

        # 1. Dry run
        dry_report = migrate_local_documents(local, r2_backend, dry_run=True)
        assert dry_report.total_scanned == 1
        assert dry_report.would_upload == 1
        assert dry_report.uploaded == 0
        client.put_object.assert_not_called()
        assert local.file_exists(key)

        # 2. Execute migration
        exec_report = migrate_local_documents(local, r2_backend, dry_run=False)
        assert exec_report.uploaded == 1
        assert exec_report.failed == 0
        client.put_object.assert_called_once()
        assert local.file_exists(key)  # Local file preserved

        # 3. Re-run is idempotent when object exists in R2
        client.head_object.side_effect = None
        client.head_object.return_value = {"ContentLength": len(content)}
        rerun_report = migrate_local_documents(local, r2_backend, dry_run=False)
        assert rerun_report.skipped_existing == 1
        assert rerun_report.uploaded == 0
