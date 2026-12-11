from __future__ import annotations

import hashlib
import os
import tempfile
from abc import ABC, abstractmethod
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Optional
from uuid import UUID

from app.core.config import Settings, get_settings

try:
    import boto3
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:  # pragma: no cover - optional until boto3 is installed in env
    boto3 = None  # type: ignore[assignment]
    BotoConfig = None  # type: ignore[assignment,misc]

    class BotoCoreError(Exception):
        pass

    class ClientError(Exception):
        def __init__(self, error_response: dict | None = None, operation_name: str = "") -> None:
            self.response = error_response or {}
            super().__init__(operation_name)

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


class StorageBackend(ABC):
    """Provider-independent interface for storing and retrieving original documents."""

    @abstractmethod
    def generate_storage_key(self, tenant_id: UUID, document_id: UUID, filename: str) -> str:
        """Generate a provider-independent storage key for a tenant document."""

    @abstractmethod
    def save_file(
        self,
        tenant_id: UUID,
        document_id: UUID,
        file_obj: BinaryIO,
        filename: str,
        mime_type: str,
    ) -> tuple[str, int, str]:
        """Validate, hash, and store a document, returning (storage_key, size_bytes, sha256)."""

    @abstractmethod
    def open_file(self, storage_key: str) -> BinaryIO:
        """Open a stored object for binary reading."""

    @abstractmethod
    def delete_file(self, storage_key: str) -> None:
        """Delete a stored object by storage key."""

    @abstractmethod
    def file_exists(self, storage_key: str) -> bool:
        """Return True if an object exists for the given storage key."""

    def validate_file(self, filename: str, mime_type: str, size_bytes: int) -> None:
        if size_bytes > settings.max_upload_bytes:
            raise StorageError(f"File size {size_bytes} exceeds limit {settings.max_upload_bytes}")

        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise StorageError(f"Extension {ext} not allowed. Allowed: {ALLOWED_EXTENSIONS}")

        if mime_type not in ALLOWED_MIME_TYPES:
            raise StorageError(f"MIME type {mime_type} not allowed. Allowed: {ALLOWED_MIME_TYPES}")

    def _validate_storage_key(self, storage_key: str) -> PurePosixPath:
        if not isinstance(storage_key, str) or not storage_key or storage_key != storage_key.strip():
            raise StorageError("Invalid storage key: key must be a non-empty string without surrounding whitespace")
        if "\x00" in storage_key or "\\" in storage_key or ":" in storage_key:
            raise StorageError("Invalid storage key: forbidden characters")
        if storage_key.startswith("/") or storage_key.endswith("/"):
            raise StorageError("Invalid storage key: leading or trailing slashes are not allowed")

        parts = storage_key.split("/")
        if len(parts) != 3 or any(part in ("", ".", "..") for part in parts):
            raise StorageError("Invalid storage key: expected {tenant_uuid}/{document_uuid}/{document_uuid}.{ext}")

        tenant_part, doc_part, filename_part = parts
        try:
            UUID(tenant_part)
            doc_uuid = UUID(doc_part)
        except ValueError as exc:
            raise StorageError("Invalid storage key: tenant and document segments must be valid UUIDs") from exc

        dot_index = filename_part.rfind(".")
        if dot_index <= 0:
            raise StorageError("Invalid storage key: missing document UUID or extension in filename")

        stem = filename_part[:dot_index]
        ext = filename_part[dot_index:].lower()
        if filename_part != f"{stem}{ext}" or ext not in ALLOWED_EXTENSIONS:
            raise StorageError("Invalid storage key: unsupported or malformed extension")

        try:
            stem_uuid = UUID(stem)
        except ValueError as exc:
            raise StorageError("Invalid storage key: filename stem must be a valid UUID") from exc

        if stem_uuid != doc_uuid:
            raise StorageError("Invalid storage key: filename UUID does not match document UUID")

        return PurePosixPath(*parts)


class LocalStorageBackend(StorageBackend):
    """Local filesystem implementation of StorageBackend."""

    def __init__(self, storage_root: Optional[str] = None) -> None:
        root_value = storage_root if storage_root is not None else settings.storage_root
        self.root = Path(root_value).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve_safe_path(self, storage_key: str) -> Path:
        rel_path = self._validate_storage_key(storage_key)
        resolved = (self.root / Path(*rel_path.parts)).resolve()
        if resolved == self.root or not resolved.is_relative_to(self.root):
            raise StorageError("Invalid storage key: path escapes storage root")
        return resolved

    def generate_storage_key(self, tenant_id: UUID, document_id: UUID, filename: str) -> str:
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise StorageError(f"Extension {ext} not allowed. Allowed: {ALLOWED_EXTENSIONS}")
        return f"{tenant_id}/{document_id}/{document_id}{ext}"

    def save_file(
        self,
        tenant_id: UUID,
        document_id: UUID,
        file_obj: BinaryIO,
        filename: str,
        mime_type: str,
    ) -> tuple[str, int, str]:
        self.validate_file(filename, mime_type, 0)  # Size checked during streaming

        storage_key = self.generate_storage_key(tenant_id, document_id, filename)
        dest_path = self._resolve_safe_path(storage_key)

        if dest_path.exists():
            raise StorageError(f"Storage object already exists: {storage_key}")

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Optional[Path] = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=dest_path.parent,
                prefix=".upload_",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                sha256_hash = hashlib.sha256()
                total_size = 0

                while chunk := file_obj.read(8192):
                    total_size += len(chunk)
                    if total_size > settings.max_upload_bytes:
                        raise StorageError(
                            f"File size exceeds limit {settings.max_upload_bytes}"
                        )
                    sha256_hash.update(chunk)
                    tmp_file.write(chunk)

                if total_size == 0:
                    raise StorageError("Empty file not allowed")

                tmp_file.flush()
                os.fsync(tmp_file.fileno())

            try:
                os.link(tmp_path, dest_path)
            except FileExistsError as exc:
                raise StorageError(f"Storage object already exists: {storage_key}") from exc

            os.unlink(tmp_path)
            tmp_path = None
            return storage_key, total_size, sha256_hash.hexdigest()
        except Exception:
            if tmp_path is not None:
                with suppress(Exception):
                    tmp_path.unlink(missing_ok=True)
            with suppress(Exception):
                if dest_path.parent != self.root and dest_path.parent.exists():
                    dest_path.parent.rmdir()
            raise

    def open_file(self, storage_key: str) -> BinaryIO:
        path = self._resolve_safe_path(storage_key)
        if not path.is_file():
            raise StorageError(f"Stored file not found: {storage_key}")
        return open(path, "rb")

    def file_exists(self, storage_key: str) -> bool:
        path = self._resolve_safe_path(storage_key)
        return path.is_file()

    def delete_file(self, storage_key: str) -> None:
        path = self._resolve_safe_path(storage_key)
        path.unlink(missing_ok=True)
        if path.parent != self.root and path.parent.exists():
            with suppress(OSError):
                path.parent.rmdir()

    def resolve_local_path(self, storage_key: str) -> Optional[Path]:
        """Local-only helper for FileResponse compatibility; remote backends stream via open_file()."""
        try:
            path = self._resolve_safe_path(storage_key)
        except StorageError:
            return None
        return path if path.is_file() else None


class R2StorageBackend(StorageBackend):
    """Cloudflare R2 (S3-compatible private object storage) implementation of StorageBackend."""

    def __init__(
        self,
        settings_obj: Optional[Settings] = None,
        client: Any = None,
        bucket_name: Optional[str] = None,
    ) -> None:
        cfg = settings_obj or settings
        if client is not None:
            resolved_bucket = (bucket_name or cfg.r2_bucket_name or "").strip()
            if not resolved_bucket:
                raise StorageError("R2_BUCKET_NAME must be configured for R2StorageBackend")
            self.bucket_name = resolved_bucket
            self._client = client
            return

        if boto3 is None:
            raise StorageError("boto3 is required when STORAGE_PROVIDER=r2")

        try:
            cfg.validate_storage_settings()
        except ValueError as exc:
            raise StorageError(str(exc)) from exc

        endpoint_url = cfg.resolved_s3_endpoint_url
        bucket = cfg.resolved_s3_bucket_name
        if not endpoint_url or not bucket:
            raise StorageError("S3 endpoint URL and bucket name are required for R2/B2 storage")

        self.bucket_name = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=cfg.resolved_s3_access_key_id,
            aws_secret_access_key=cfg.resolved_s3_secret_access_key,
            region_name=cfg.resolved_s3_region,
            config=BotoConfig(signature_version="s3v4") if BotoConfig is not None else None,
        )

    @staticmethod
    def _is_not_found_error(exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        if not isinstance(response, dict):
            return False
        error_info = response.get("Error") or {}
        code = str(error_info.get("Code", ""))
        status_code = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return code in {"404", "NoSuchKey", "NotFound"} or status_code == 404

    def generate_storage_key(self, tenant_id: UUID, document_id: UUID, filename: str) -> str:
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise StorageError(f"Extension {ext} not allowed. Allowed: {ALLOWED_EXTENSIONS}")
        return f"{tenant_id}/{document_id}/{document_id}{ext}"

    def save_file(
        self,
        tenant_id: UUID,
        document_id: UUID,
        file_obj: BinaryIO,
        filename: str,
        mime_type: str,
    ) -> tuple[str, int, str]:
        self.validate_file(filename, mime_type, 0)

        storage_key = self.generate_storage_key(tenant_id, document_id, filename)
        self._validate_storage_key(storage_key)

        if self.file_exists(storage_key):
            raise StorageError(f"Storage object already exists: {storage_key}")

        with tempfile.SpooledTemporaryFile(max_size=5 * 1024 * 1024, mode="w+b") as buffer:
            sha256_hash = hashlib.sha256()
            total_size = 0

            while chunk := file_obj.read(8192):
                total_size += len(chunk)
                if total_size > settings.max_upload_bytes:
                    raise StorageError(
                        f"File size exceeds limit {settings.max_upload_bytes}"
                    )
                sha256_hash.update(chunk)
                buffer.write(chunk)

            if total_size == 0:
                raise StorageError("Empty file not allowed")

            buffer.seek(0)
            sha256_hex = sha256_hash.hexdigest()

            try:
                self._client.put_object(
                    Bucket=self.bucket_name,
                    Key=storage_key,
                    Body=buffer,
                    ContentType=mime_type,
                    Metadata={"sha256": sha256_hex},
                )
            except (ClientError, BotoCoreError) as exc:
                raise StorageError(f"Failed to upload object to R2: {storage_key}") from exc

            return storage_key, total_size, sha256_hex

    def open_file(self, storage_key: str) -> BinaryIO:
        self._validate_storage_key(storage_key)
        try:
            response = self._client.get_object(Bucket=self.bucket_name, Key=storage_key)
        except (ClientError, BotoCoreError) as exc:
            if self._is_not_found_error(exc):
                raise StorageError(f"Stored file not found: {storage_key}") from exc
            raise StorageError(f"Failed to read object from R2: {storage_key}") from exc

        body = response.get("Body") if isinstance(response, dict) else None
        if body is None:
            raise StorageError(f"Stored file body missing from R2 response: {storage_key}")
        return body

    def file_exists(self, storage_key: str) -> bool:
        self._validate_storage_key(storage_key)
        try:
            self._client.head_object(Bucket=self.bucket_name, Key=storage_key)
            return True
        except (ClientError, BotoCoreError) as exc:
            if self._is_not_found_error(exc):
                return False
            raise StorageError(f"Failed to check object existence in R2: {storage_key}") from exc

    def delete_file(self, storage_key: str) -> None:
        self._validate_storage_key(storage_key)
        try:
            self._client.delete_object(Bucket=self.bucket_name, Key=storage_key)
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"Failed to delete object from R2: {storage_key}") from exc


def get_storage_backend(settings_obj: Optional[Settings] = None) -> StorageBackend:
    """Select and initialize the configured storage backend."""
    cfg = settings_obj or settings
    try:
        cfg.validate_storage_settings()
    except ValueError as exc:
        raise StorageError(str(exc)) from exc

    provider = (cfg.storage_provider or "local").strip().lower()
    if provider == "local":
        return LocalStorageBackend(storage_root=cfg.storage_root)
    if provider in ("r2", "b2"):
        return R2StorageBackend(settings_obj=cfg)
    raise StorageError(f"Unsupported STORAGE_PROVIDER: {cfg.storage_provider}")


LocalStorageService = LocalStorageBackend
StorageService = LocalStorageBackend
storage_service: StorageBackend = get_storage_backend()
