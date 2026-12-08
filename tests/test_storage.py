from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock
from uuid import uuid4

import pytest

from app.services.storage import StorageService, StorageError


class TestStorageService:
    """Test storage service."""

    @pytest.fixture
    def temp_storage(self) -> Path:
        with tempfile.TemporaryDirectory() as tmpdir:
            yield Path(tmpdir)

    @pytest.fixture
    def storage_service(self, temp_storage: Path) -> StorageService:
        with patch("app.services.storage.settings") as mock_settings:
            mock_settings.storage_root = str(temp_storage)
            mock_settings.max_upload_bytes = 25 * 1024 * 1024
            service = StorageService()
            return service

    def test_save_file_success(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        file_content = b"Test file content"
        filename = "test.txt"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        storage_key, size, sha256 = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        assert storage_key == f"{tenant_id}/{document_id}/{document_id}.txt"
        assert storage_service.file_exists(storage_key)
        assert size == len(file_content)
        assert sha256 == hashlib.sha256(file_content).hexdigest()

        with storage_service.open_file(storage_key) as stored:
            assert stored.read() == file_content

        # Verify path structure on local disk
        expected_path = temp_storage / str(tenant_id) / str(document_id) / f"{document_id}.txt"
        assert expected_path.exists()
        assert storage_service.resolve_local_path(storage_key) == expected_path.resolve()

    def test_save_file_with_pdf_extension(
        self, storage_service: StorageService
    ) -> None:
        file_content = b"%PDF-1.4 test"
        filename = "document.pdf"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        storage_key, _, _ = storage_service.save_file(
            uuid4(), uuid4(), file_obj, filename, "application/pdf"
        )

        assert storage_key.endswith(".pdf")

    def test_save_file_without_extension(
        self, storage_service: StorageService
    ) -> None:
        # Files without extension should be rejected
        file_content = b"content"
        filename = "noextension"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        with pytest.raises(StorageError, match="Extension.*not allowed"):
            storage_service.save_file(uuid4(), uuid4(), file_obj, filename, "text/plain")

    def test_save_file_exceeds_size_limit(
        self, storage_service: StorageService
    ) -> None:
        large_content = b"x" * (25 * 1024 * 1024 + 1)
        filename = "large.txt"

        from io import BytesIO
        file_obj = BytesIO(large_content)

        with pytest.raises(StorageError, match="exceeds limit"):
            storage_service.save_file(uuid4(), uuid4(), file_obj, filename, "text/plain")

    def test_save_empty_file_raises_error(
        self, storage_service: StorageService
    ) -> None:
        file_content = b""
        filename = "empty.txt"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        with pytest.raises(StorageError, match="Empty file not allowed"):
            storage_service.save_file(uuid4(), uuid4(), file_obj, filename, "text/plain")

    def test_save_file_creates_correct_directory_structure(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        file_content = b"test"
        filename = "test.txt"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        storage_key, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        # Verify directory structure
        tenant_dir = temp_storage / str(tenant_id)
        document_dir = tenant_dir / str(document_id)
        assert tenant_dir.exists()
        assert document_dir.exists()
        assert storage_key == f"{tenant_id}/{document_id}/{document_id}.txt"
        assert (document_dir / f"{document_id}.txt").exists()

    def test_delete_file(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        file_content = b"test content"
        filename = "test.txt"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        storage_key, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        assert storage_service.file_exists(storage_key)

        storage_service.delete_file(storage_key)

        assert not storage_service.file_exists(storage_key)
        # Document directory should be removed when empty
        document_dir = temp_storage / str(tenant_id) / str(document_id)
        assert not document_dir.exists()

    def test_delete_nonexistent_file(
        self, storage_service: StorageService
    ) -> None:
        # Should not raise
        doc_id = uuid4()
        storage_service.delete_file(f"{uuid4()}/{doc_id}/{doc_id}.txt")

    def test_validate_file_valid_pdf(self, storage_service: StorageService) -> None:
        # Should not raise
        storage_service.validate_file("doc.pdf", "application/pdf", 1000)

    def test_validate_file_valid_docx(self, storage_service: StorageService) -> None:
        storage_service.validate_file(
            "doc.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            1000
        )

    def test_validate_file_valid_md(self, storage_service: StorageService) -> None:
        storage_service.validate_file("readme.md", "text/markdown", 1000)

    def test_validate_file_valid_txt(self, storage_service: StorageService) -> None:
        storage_service.validate_file("readme.txt", "text/plain", 1000)

    def test_validate_file_invalid_extension(
        self, storage_service: StorageService
    ) -> None:
        with pytest.raises(StorageError, match="Extension.*not allowed"):
            storage_service.validate_file("test.exe", "application/octet-stream", 1000)

    def test_validate_file_invalid_mime_type(
        self, storage_service: StorageService
    ) -> None:
        with pytest.raises(StorageError, match="MIME type.*not allowed"):
            storage_service.validate_file(
                "test.txt", "application/xyz", 1000
            )

    def test_validate_file_too_large(
        self, storage_service: StorageService
    ) -> None:
        with pytest.raises(StorageError, match="exceeds limit"):
            storage_service.validate_file("test.txt", "text/plain", 26 * 1024 * 1024)

    def test_generate_storage_key(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        filename = "../../etc/passwd.pdf"

        key = storage_service.generate_storage_key(tenant_id, document_id, filename)

        assert key == f"{tenant_id}/{document_id}/{document_id}.pdf"

    def test_validate_file_case_insensitive_extension(
        self, storage_service: StorageService
    ) -> None:
        # Should work with uppercase extensions
        storage_service.validate_file("DOC.PDF", "application/pdf", 1000)
        storage_service.validate_file("Doc.Docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", 1000)


class TestStorageServiceEdgeCases:
    """Test edge cases for storage service."""

    @pytest.fixture
    def temp_storage(self) -> Path:
        with tempfile.TemporaryDirectory() as tmpdir:
            yield Path(tmpdir)

    @pytest.fixture
    def storage_service(self, temp_storage: Path) -> StorageService:
        with patch("app.services.storage.settings") as mock_settings:
            mock_settings.storage_root = str(temp_storage)
            mock_settings.max_upload_bytes = 25 * 1024 * 1024
            return StorageService()

    def test_save_file_streaming_large_file(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        # Test that file is streamed in chunks (8KB)
        tenant_id = uuid4()
        document_id = uuid4()
        chunk_size = 8192
        num_chunks = 100
        total_size = chunk_size * num_chunks

        from io import BytesIO
        content = b"x" * chunk_size
        file_obj = BytesIO(content * num_chunks)

        storage_key, size, sha256 = storage_service.save_file(
            tenant_id, document_id, file_obj, "large.txt", "text/plain"
        )

        assert size == total_size
        assert storage_service.file_exists(storage_key)

    def test_sha256_calculation_correct(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        content = b"Hello, World!"
        expected_hash = hashlib.sha256(content).hexdigest()

        from io import BytesIO
        file_obj = BytesIO(content)

        _, _, sha256 = storage_service.save_file(
            tenant_id, document_id, file_obj, "test.txt", "text/plain"
        )

        assert sha256 == expected_hash

    def test_overwrite_existing_document_key_rejected(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        filename = "test.txt"
        content = b"test content"

        from io import BytesIO
        file_obj = BytesIO(content)

        # Save first file
        key1, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        # Second save to the exact same key must fail without overwriting
        with pytest.raises(StorageError, match="already exists"):
            storage_service.save_file(
                tenant_id, document_id, BytesIO(b"different content"), filename, "text/plain"
            )

        with storage_service.open_file(key1) as stored:
            assert stored.read() == content
        # No stray temp files left behind
        doc_dir = temp_storage / str(tenant_id) / str(document_id)
        assert [p.name for p in doc_dir.iterdir()] == [f"{document_id}.txt"]

    def test_concurrent_uploads_distinct_document_ids_isolated(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        doc1 = uuid4()
        doc2 = uuid4()

        from io import BytesIO
        key1, _, _ = storage_service.save_file(
            tenant_id, doc1, BytesIO(b"doc one"), "a.txt", "text/plain"
        )
        key2, _, _ = storage_service.save_file(
            tenant_id, doc2, BytesIO(b"doc two"), "b.txt", "text/plain"
        )

        assert key1 != key2
        with storage_service.open_file(key1) as f1, storage_service.open_file(key2) as f2:
            assert f1.read() == b"doc one"
            assert f2.read() == b"doc two"

    def test_failed_read_cleans_up_temp_file(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()

        class FailingStream:
            def __init__(self) -> None:
                self._calls = 0

            def read(self, _size: int = -1) -> bytes:
                self._calls += 1
                if self._calls == 1:
                    return b"partial"
                raise RuntimeError("stream interrupted")

        with pytest.raises(RuntimeError, match="stream interrupted"):
            storage_service.save_file(
                tenant_id, document_id, FailingStream(), "fail.txt", "text/plain"
            )

        doc_dir = temp_storage / str(tenant_id) / str(document_id)
        assert not doc_dir.exists()

    def test_same_filename_different_document_ids_isolated(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        doc1 = uuid4()
        doc2 = uuid4()

        from io import BytesIO
        key1, _, _ = storage_service.save_file(
            tenant_id, doc1, BytesIO(b"%PDF-1.4 one"), "report.pdf", "application/pdf"
        )
        key2, _, _ = storage_service.save_file(
            tenant_id, doc2, BytesIO(b"%PDF-1.4 two"), "report.pdf", "application/pdf"
        )

        assert key1 == f"{tenant_id}/{doc1}/{doc1}.pdf"
        assert key2 == f"{tenant_id}/{doc2}/{doc2}.pdf"
        assert key1 != key2
        with storage_service.open_file(key1) as f1, storage_service.open_file(key2) as f2:
            assert f1.read() == b"%PDF-1.4 one"
            assert f2.read() == b"%PDF-1.4 two"

    @pytest.mark.parametrize(
        "bad_key",
        [
            "",
            "   ",
            f" {uuid4()}/{uuid4()}/{uuid4()}.txt",
            f"{uuid4()}/{uuid4()}/{uuid4()}.txt/",
            "/etc/passwd",
            "../secret.txt",
            "tenant/../../secret.txt",
            "tenant\\doc\\file.txt",
            f"{uuid4()}//{uuid4()}/{uuid4()}.txt",
            f"{uuid4()}/./{uuid4()}.txt",
            f"{uuid4()}/{uuid4()}/{uuid4()}\x00.txt",
            "C:foo.txt",
            f"{uuid4()}/{uuid4()}",
            f"{uuid4()}/{uuid4()}/{uuid4()}/{uuid4()}.txt",
            f"not-a-uuid/{uuid4()}/{uuid4()}.txt",
            f"{uuid4()}/not-a-uuid/not-a-uuid.txt",
            f"{uuid4()}/{uuid4()}/{uuid4()}.txt",  # mismatched doc vs filename UUID
            f"{uuid4()}/{uuid4()}/file.exe",
        ],
    )
    def test_path_traversal_and_malformed_keys_rejected(
        self, storage_service: StorageService, bad_key: str
    ) -> None:
        with pytest.raises(StorageError, match="Invalid storage key"):
            storage_service.open_file(bad_key)
        with pytest.raises(StorageError, match="Invalid storage key"):
            storage_service.delete_file(bad_key)
        with pytest.raises(StorageError, match="Invalid storage key"):
            storage_service.file_exists(bad_key)
        assert storage_service.resolve_local_path(bad_key) is None

    def test_open_nonexistent_file_raises_storage_error(
        self, storage_service: StorageService
    ) -> None:
        doc_id = uuid4()
        with pytest.raises(StorageError, match="not found"):
            storage_service.open_file(f"{uuid4()}/{doc_id}/{doc_id}.txt")

    def test_special_characters_in_filename(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        # Filename with special chars - should use extension from it
        filename = "test file (1).pdf"

        from io import BytesIO
        file_obj = BytesIO(b"%PDF test")

        storage_key, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "application/pdf"
        )

        assert storage_key.endswith(".pdf")

    def test_unicode_filename(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        filename = "测试文档.pdf"  # Chinese filename

        from io import BytesIO
        file_obj = BytesIO(b"%PDF test")

        storage_key, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "application/pdf"
        )

        assert storage_key.endswith(".pdf")