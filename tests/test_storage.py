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

        dest_path, size, sha256 = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        assert dest_path.exists()
        assert size == len(file_content)
        assert sha256 == hashlib.sha256(file_content).hexdigest()
        assert dest_path.name == f"{document_id}.txt"

        # Verify path structure
        expected_path = temp_storage / str(tenant_id) / str(document_id)
        assert dest_path.parent == expected_path

    def test_save_file_with_pdf_extension(
        self, storage_service: StorageService
    ) -> None:
        file_content = b"%PDF-1.4 test"
        filename = "document.pdf"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        dest_path, _, _ = storage_service.save_file(
            uuid4(), uuid4(), file_obj, filename, "application/pdf"
        )

        assert dest_path.suffix == ".pdf"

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

        dest_path, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        # Verify directory structure
        tenant_dir = temp_storage / str(tenant_id)
        document_dir = tenant_dir / str(document_id)
        assert tenant_dir.exists()
        assert document_dir.exists()
        assert dest_path == document_dir / f"{document_id}.txt"

    def test_delete_file(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        file_content = b"test content"
        filename = "test.txt"

        from io import BytesIO
        file_obj = BytesIO(file_content)

        dest_path, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        assert dest_path.exists()

        storage_service.delete_file(tenant_id, document_id)

        # Document directory should be removed
        document_dir = temp_storage / str(tenant_id) / str(document_id)
        assert not document_dir.exists()

    def test_delete_nonexistent_file(
        self, storage_service: StorageService
    ) -> None:
        # Should not raise
        storage_service.delete_file(uuid4(), uuid4())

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

    def test_generate_storage_path(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        filename = "document.pdf"

        path = storage_service.generate_storage_path(tenant_id, document_id, filename)

        expected_name = f"{document_id}.pdf"
        assert path.name == expected_name
        assert path.parent.name == str(document_id)
        assert path.parent.parent.name == str(tenant_id)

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

        dest_path, size, sha256 = storage_service.save_file(
            tenant_id, document_id, file_obj, "large.txt", "text/plain"
        )

        assert size == total_size
        assert dest_path.exists()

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

    def test_multiple_files_same_tenant_document(
        self, storage_service: StorageService, temp_storage: Path
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        filename = "test.txt"
        content = b"test content"

        from io import BytesIO
        file_obj = BytesIO(content)

        # Save first file
        path1, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        # Save second file (should overwrite or create new)
        file_obj = BytesIO(b"different content")
        path2, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "text/plain"
        )

        assert path1 == path2
        # Should have overwritten
        assert path1.read_bytes() == b"different content"

    def test_special_characters_in_filename(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        # Filename with special chars - should use extension from it
        filename = "test file (1).pdf"

        from io import BytesIO
        file_obj = BytesIO(b"%PDF test")

        dest_path, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "application/pdf"
        )

        assert dest_path.suffix == ".pdf"


    def test_unicode_filename(
        self, storage_service: StorageService
    ) -> None:
        tenant_id = uuid4()
        document_id = uuid4()
        filename = "测试文档.pdf"  # Chinese filename

        from io import BytesIO
        file_obj = BytesIO(b"%PDF test")

        dest_path, _, _ = storage_service.save_file(
            tenant_id, document_id, file_obj, filename, "application/pdf"
        )

        assert dest_path.suffix == ".pdf"