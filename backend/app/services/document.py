from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Optional
from uuid import UUID, uuid4

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.document import Document, DocumentStatus
from app.models.folder import Folder
from app.models.job import IngestionJob
from app.repositories.document import DocumentRepository, IngestionJobRepository
from app.services.storage import LocalStorageService, StorageError, storage_service
from app.services.policy import PolicyEvaluator, evaluate_document_access
from app.services.identity import IdentityContext

settings = get_settings()
logger = logging.getLogger(__name__)


class DocumentService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.job_repo = IngestionJobRepository(db)

    async def validate_folder(self, folder_id: UUID, tenant_id: UUID) -> Optional[Folder]:
        if not folder_id:
            return None
        from sqlalchemy import select
        stmt = select(Folder).where(
            Folder.id == folder_id,
            Folder.tenant_id == tenant_id,
            Folder.deleted_at.is_(None),
        )
        result = await self.db.execute(stmt)
        folder = result.scalar_one_or_none()
        if not folder:
            raise ValueError("Folder not found or access denied")
        return folder

    async def check_duplicate(self, tenant_id: UUID, sha256: str) -> Optional[Document]:
        stmt = select(Document).where(
            Document.tenant_id == tenant_id,
            Document.sha256 == sha256,
            Document.deleted_at.is_(None),
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def check_duplicate_filename(
        self,
        tenant_id: UUID,
        filename: str,
        folder_id: Optional[UUID],
    ) -> Optional[Document]:
        folder_filter = (
            Document.folder_id == folder_id
            if folder_id is not None
            else Document.folder_id.is_(None)
        )
        stmt = select(Document).where(
            Document.tenant_id == tenant_id,
            folder_filter,
            func.lower(Document.filename) == filename.strip().lower(),
            Document.deleted_at.is_(None),
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    def _compute_sha256(file_obj: BinaryIO) -> str:
        pos = file_obj.tell()
        hasher = hashlib.sha256()
        while chunk := file_obj.read(65536):
            hasher.update(chunk)
        file_obj.seek(pos)
        return hasher.hexdigest()

    async def create_document(
        self,
        tenant_id: UUID,
        owner_id: UUID,
        file_obj,
        filename: str,
        mime_type: str,
        size_bytes: int,
        folder_id: Optional[UUID] = None,
    ) -> tuple[Document, IngestionJob]:
        folder = await self.validate_folder(folder_id, tenant_id)
        effective_sensitivity = 0
        if folder is not None:
            effective_sensitivity = await PolicyEvaluator(self.db).get_effective_folder_sensitivity(folder.id)

        existing_by_name = await self.check_duplicate_filename(tenant_id, filename, folder_id)
        if existing_by_name:
            raise ValueError(
                f"Document with filename '{filename}' already exists in this folder: {existing_by_name.id}"
            )

        pre_sha256 = self._compute_sha256(file_obj)
        existing_by_hash = await self.check_duplicate(tenant_id, pre_sha256)
        if existing_by_hash:
            raise ValueError(f"Document with same content already exists: {existing_by_hash.id}")

        document_id = uuid4()
        storage_key, total_size, sha256 = await asyncio.to_thread(
            storage_service.save_file,
            tenant_id,
            document_id,
            file_obj,
            filename,
            mime_type,
        )

        try:

            document = await self.doc_repo.create(
                document_id=document_id,
                tenant_id=tenant_id,
                owner_id=owner_id,
                title=PurePosixPath(filename).stem,
                filename=filename,
                mime_type=mime_type,
                size_bytes=total_size,
                sha256=sha256,
                storage_path=storage_key,
                sensitivity=effective_sensitivity,
                folder_id=folder_id,
            )

            idempotency_key = f"{document.id}:{secrets.token_urlsafe(16)}"
            job = await self.job_repo.create(
                document_id=document.id,
                tenant_id=tenant_id,
                payload={
                    "storage_path": storage_key,
                    "mime_type": mime_type,
                    "sensitivity": effective_sensitivity,
                    "acl_source": {"allowed_roles": [], "allowed_groups": [], "allowed_users": [], "denied_users": []},
                },
                idempotency_key=idempotency_key,
            )

            await self._log_document_audit(
                tenant_id=tenant_id,
                user_id=owner_id,
                event_type="document.uploaded",
                metadata={
                    "document_id": str(document.id),
                    "filename": filename,
                    "mime_type": mime_type,
                    "size_bytes": total_size,
                    "folder_id": str(folder_id) if folder_id else None,
                },
            )

            return document, job
        except Exception:
            with suppress(Exception):
                await asyncio.to_thread(storage_service.delete_file, storage_key)
            raise

    async def _log_document_audit(
        self,
        tenant_id: UUID,
        user_id: Optional[UUID],
        event_type: str,
        metadata: dict,
    ) -> None:
        from app.services.audit import log_audit_event

        await log_audit_event(
            db=self.db,
            tenant_id=tenant_id,
            user_id=user_id,
            event_type=event_type,
            request_id=uuid4(),
            ip=None,
            metadata=metadata,
        )

    async def _get_identity_context(self, user_id: UUID, tenant_id: UUID) -> Optional[IdentityContext]:
        from app.services.identity import resolve_identity
        return await resolve_identity(self.db, user_id, tenant_id)

    async def _authorize_document_access(
        self,
        user_id: UUID,
        document: Document,
        folder: Optional[Folder] = None,
    ) -> bool:
        identity = await self._get_identity_context(user_id, document.tenant_id)
        if not identity:
            return False

        result = await evaluate_document_access(self.db, identity, document, folder)
        return result.allowed

    async def get_document(
        self,
        document_id: UUID,
        tenant_id: UUID,
        include_deleted: bool = False,
        user_id: Optional[UUID] = None,
    ) -> Optional[Document]:
        document = await self.doc_repo.get_by_id_tenant(document_id, tenant_id, include_deleted=include_deleted)
        if not document:
            return None

        if user_id:
            folder = None
            if document.folder_id:
                folder = await self.db.get(Folder, document.folder_id)
            authorized = await self._authorize_document_access(user_id, document, folder)
            if not authorized:
                return None

        return document

    async def list_documents(
        self,
        tenant_id: UUID,
        skip: int = 0,
        limit: int = 50,
        folder_id: Optional[UUID] = None,
        status: Optional[str] = None,
        user_id: Optional[UUID] = None,
    ) -> tuple[list[Document], int]:
        if user_id is None:
            return await self.doc_repo.list_by_tenant(tenant_id, skip, limit, folder_id, status)

        identity = await self._get_identity_context(user_id, tenant_id)
        if not identity:
            return [], 0

        documents, _ = await self.doc_repo.list_by_tenant(
            tenant_id, skip=0, limit=None, folder_id=folder_id, status=status
        )
        folder_ids = {doc.folder_id for doc in documents if doc.folder_id is not None}
        folders_by_id: dict[UUID, Folder] = {}
        if folder_ids:
            folder_result = await self.db.execute(
                select(Folder).where(Folder.id.in_(folder_ids))
            )
            folders_by_id = {f.id: f for f in folder_result.scalars().all()}

        authorized_docs: list[Document] = []
        for doc in documents:
            folder = folders_by_id.get(doc.folder_id) if doc.folder_id else None
            result = await evaluate_document_access(self.db, identity, doc, folder)
            if result.allowed:
                authorized_docs.append(doc)

        total = len(authorized_docs)
        return authorized_docs[skip : skip + limit], total

    async def update_document(
        self,
        document_id: UUID,
        tenant_id: UUID,
        title: Optional[str] = None,
        folder_id: Optional[UUID] = None,
        sensitivity: Optional[int] = None,
        user_id: Optional[UUID] = None,
    ) -> Optional[Document]:
        document = await self.doc_repo.get_by_id_tenant(document_id, tenant_id)
        if not document:
            return None

        if folder_id:
            await self.validate_folder(folder_id, tenant_id)

        if user_id:
            folder = None
            if folder_id:
                folder = await self.db.get(Folder, folder_id)
            elif document.folder_id:
                folder = await self.db.get(Folder, document.folder_id)
            authorized = await self._authorize_document_access(user_id, document, folder)
            if not authorized:
                return None

        target_folder_id = folder_id if folder_id is not None else document.folder_id
        effective_sensitivity = sensitivity
        if target_folder_id is not None:
            folder_sens = await PolicyEvaluator(self.db).get_effective_folder_sensitivity(target_folder_id)
            base_sens = sensitivity if sensitivity is not None else document.sensitivity
            if folder_sens > base_sens:
                effective_sensitivity = folder_sens

        updated = await self.doc_repo.update(document, title, folder_id, effective_sensitivity)
        await self._log_document_audit(
            tenant_id=tenant_id,
            user_id=user_id,
            event_type="document.updated",
            metadata={
                "document_id": str(updated.id),
                "title": updated.title,
                "folder_id": str(updated.folder_id) if updated.folder_id else None,
                "sensitivity": updated.sensitivity,
            },
        )
        return updated

    async def delete_document(
        self,
        document_id: UUID,
        tenant_id: UUID,
        user_id: Optional[UUID] = None,
    ) -> bool:
        document = await self.doc_repo.get_by_id_tenant(document_id, tenant_id, include_deleted=False)
        if not document:
            return False

        if user_id:
            folder = None
            if document.folder_id:
                folder = await self.db.get(Folder, document.folder_id)
            authorized = await self._authorize_document_access(user_id, document, folder)
            if not authorized:
                return False

        storage_key = document.storage_path
        await self.doc_repo.delete(document)
        await self._log_document_audit(
            tenant_id=tenant_id,
            user_id=user_id,
            event_type="document.deleted",
            metadata={"document_id": str(document_id), "filename": document.filename},
        )

        sync_session = getattr(self.db, "sync_session", None)
        if isinstance(sync_session, Session):
            executed = False

            def _delete_after_commit(_session) -> None:
                nonlocal executed
                if executed:
                    return
                executed = True
                if event.contains(_session, "after_rollback", _cancel_on_rollback):
                    event.remove(_session, "after_rollback", _cancel_on_rollback)
                try:
                    storage_service.delete_file(storage_key)
                except Exception:
                    logger.exception("Failed to delete stored file after DB commit: %s", storage_key)

            def _cancel_on_rollback(_session) -> None:
                nonlocal executed
                executed = True
                if event.contains(_session, "after_commit", _delete_after_commit):
                    event.remove(_session, "after_commit", _delete_after_commit)

            event.listen(sync_session, "after_commit", _delete_after_commit, once=True)
            event.listen(sync_session, "after_rollback", _cancel_on_rollback, once=True)

        return True

    async def get_status(
        self,
        document_id: UUID,
        tenant_id: UUID,
        user_id: Optional[UUID] = None,
    ) -> Optional[dict]:
        document = await self.doc_repo.get_by_id_tenant(document_id, tenant_id, include_deleted=True)
        if not document:
            return None

        if user_id:
            folder = None
            if document.folder_id:
                folder = await self.db.get(Folder, document.folder_id)
            authorized = await self._authorize_document_access(user_id, document, folder)
            if not authorized:
                return None

        job = await self.doc_repo.get_latest_job(document_id)
        chunks_count = await self.doc_repo.get_chunks_count(document_id)

        return {
            "document_id": str(document.id),
            "title": document.title,
            "filename": document.filename,
            "status": document.status,
            "job_status": job.status if job else None,
            "job_error": job.last_error if job else None,
            "chunks_count": chunks_count,
            "created_at": document.created_at,
            "updated_at": document.updated_at,
        }

    async def download_file(
        self,
        document_id: UUID,
        tenant_id: UUID,
        user_id: Optional[UUID] = None,
    ) -> Optional[tuple[Path, str]]:
        document = await self.doc_repo.get_by_id_tenant(document_id, tenant_id)
        if not document:
            return None

        if user_id:
            folder = None
            if document.folder_id:
                folder = await self.db.get(Folder, document.folder_id)
            authorized = await self._authorize_document_access(user_id, document, folder)
            if not authorized:
                return None

        try:
            if not await asyncio.to_thread(storage_service.file_exists, document.storage_path):
                return None
        except StorageError:
            return None

        if isinstance(storage_service, LocalStorageService):
            path = storage_service.resolve_local_path(document.storage_path)
            if not path:
                return None
            await self._log_document_audit(
                tenant_id=tenant_id,
                user_id=user_id,
                event_type="document.downloaded",
                metadata={"document_id": str(document.id), "filename": document.filename},
            )
            return path, document.filename

        return None

    async def open_download_stream(
        self,
        document_id: UUID,
        tenant_id: UUID,
        user_id: Optional[UUID] = None,
    ) -> Optional[tuple[BinaryIO, str]]:
        document = await self.doc_repo.get_by_id_tenant(document_id, tenant_id)
        if not document:
            return None

        if user_id:
            folder = None
            if document.folder_id:
                folder = await self.db.get(Folder, document.folder_id)
            authorized = await self._authorize_document_access(user_id, document, folder)
            if not authorized:
                return None

        try:
            stream = await asyncio.to_thread(storage_service.open_file, document.storage_path)
        except StorageError:
            return None

        await self._log_document_audit(
            tenant_id=tenant_id,
            user_id=user_id,
            event_type="document.downloaded",
            metadata={"document_id": str(document.id), "filename": document.filename},
        )

        return stream, document.filename

    async def reprocess_document(
        self,
        document_id: UUID,
        tenant_id: UUID,
        user_id: Optional[UUID] = None,
    ) -> Optional[IngestionJob]:
        document = await self.doc_repo.get_by_id_tenant(document_id, tenant_id)
        if not document:
            return None

        if user_id:
            folder = None
            if document.folder_id:
                folder = await self.db.get(Folder, document.folder_id)
            authorized = await self._authorize_document_access(user_id, document, folder)
            if not authorized:
                return None

        from app.services.policy import build_document_acl_metadata
        effective_sensitivity, live_acl = await build_document_acl_metadata(self.db, document)
        serialized_acl = {
            "allowed_roles": live_acl["allowed_roles"],
            "allowed_groups": [str(g) for g in live_acl["allowed_groups"]],
            "allowed_users": [str(u) for u in live_acl["allowed_users"]],
            "denied_users": [str(u) for u in live_acl["denied_users"]],
        }

        document.status = DocumentStatus.pending.value
        await self.db.flush()

        idempotency_key = f"{document.id}:{secrets.token_urlsafe(16)}"
        job = await self.job_repo.create(
            document_id=document.id,
            tenant_id=tenant_id,
            payload={
                "storage_path": document.storage_path,
                "mime_type": document.mime_type,
                "sensitivity": effective_sensitivity,
                "acl_source": serialized_acl,
            },
            idempotency_key=idempotency_key,
        )
        await self._log_document_audit(
            tenant_id=tenant_id,
            user_id=user_id,
            event_type="document.reprocessed",
            metadata={"document_id": str(document.id), "job_id": str(job.id)},
        )
        return job