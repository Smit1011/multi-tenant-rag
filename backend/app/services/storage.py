from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from uuid import UUID

from app.core.config import get_settings

settings = get_settings()

ALLOWED_MIME_TYPES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/markdown",
    "text/plain",
}

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".md", ".txt"}


class StorageError(Exception):
    pass


class StorageService:
    def __init__(self) -> None:
        self.root = Path(settings.storage_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _tenant_document_path(self, tenant_id: UUID, document_id: UUID) -> Path:
        path = self.root / str(tenant_id) / str(document_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def validate_file(self, filename: str, mime_type: str, size_bytes: int) -> None:
        if size_bytes > settings.max_upload_bytes:
            raise StorageError(f"File size {size_bytes} exceeds limit {settings.max_upload_bytes}")

        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise StorageError(f"Extension {ext} not allowed. Allowed: {ALLOWED_EXTENSIONS}")

        if mime_type not in ALLOWED_MIME_TYPES:
            raise StorageError(f"MIME type {mime_type} not allowed. Allowed: {ALLOWED_MIME_TYPES}")

    def generate_storage_path(self, tenant_id: UUID, document_id: UUID, filename: str) -> Path:
        path = self._tenant_document_path(tenant_id, document_id)
        ext = Path(filename).suffix.lower()
        safe_name = f"{document_id}{ext}"
        return path / safe_name

    def save_file(
        self,
        tenant_id: UUID,
        document_id: UUID,
        file_obj,
        filename: str,
        mime_type: str,
    ) -> tuple[Path, int, str]:
        self.validate_file(filename, mime_type, 0)  # Size checked separately

        dest_path = self.generate_storage_path(tenant_id, document_id, filename)

        sha256_hash = hashlib.sha256()
        total_size = 0

        with open(dest_path, "wb") as dest:
            while chunk := file_obj.read(8192):
                total_size += len(chunk)
                if total_size > settings.max_upload_bytes:
                    dest_path.unlink(missing_ok=True)
                    raise StorageError(f"File size exceeds limit {settings.max_upload_bytes}")
                sha256_hash.update(chunk)
                dest.write(chunk)

        if total_size == 0:
            dest_path.unlink(missing_ok=True)
            raise StorageError("Empty file not allowed")

        return dest_path, total_size, sha256_hash.hexdigest()

    def delete_file(self, tenant_id: UUID, document_id: UUID) -> None:
        path = self._tenant_document_path(tenant_id, document_id)
        if path.exists():
            shutil.rmtree(path)

    def get_file_path(self, tenant_id: UUID, document_id: UUID, filename: str) -> Optional[Path]:
        path = self._tenant_document_path(tenant_id, document_id)
        ext = Path(filename).suffix.lower()
        expected = path / f"{document_id}{ext}"
        if expected.exists():
            return expected
        return None


storage_service = StorageService()