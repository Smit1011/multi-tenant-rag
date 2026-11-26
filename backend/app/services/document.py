from __future__ import annotations

import hashlib
import secrets
from datetime import datetime
from pathlib import Path
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.document import Document, DocumentStatus
from app.models.folder import Folder
from app.models.job import IngestionJob
from app.repositories.document import DocumentRepository, IngestionJobRepository
from app.services.storage import storage_service
from app.services.policy import PolicyEvaluator, evaluate_document_access
from app.services.identity import IdentityContext

settings = get_settings()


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
        from sqlalchemy import select
        stmt = select(Document).where(
            Document.tenant_id == tenant_id,
            Document.sha256 == sha256,
            Document.deleted_at.is_(None),
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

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

        storage_path, total_size, sha256 = storage_service.save_file(
            tenant_id, UUID("00000000-0000-0000-0000-000000000000"), file_obj, filename, mime_type
        )

        existing = await self.check_duplicate(tenant_id, sha256)
        if existing:
            storage_path.unlink(missing_ok=True)
            raise ValueError(f"Document with same content already exists: {existing.id}")

        document = await self.doc_repo.create(
            tenant_id=tenant_id,
            owner_id=owner_id,
            title=Path(filename).stem,
            filename=filename,
            mime_type=mime_type,
            size_bytes=total_size,
            sha256=sha256,
            storage_path=str(storage_path),
            sensitivity=effective_sensitivity,
            folder_id=folder_id,
        )

        storage_path = self._move_file_to_document(tenant_id, document.id, storage_path)

        document.storage_path = str(storage_path)
        await self.db.flush()

        idempotency_key = f"{document.id}:{secrets.token_urlsafe(16)}"
        job = await self.job_repo.create(
            document_id=document.id,
            tenant_id=tenant_id,
            payload={
                "storage_path": str(storage_path),
                "mime_type": mime_type,
                "sensitivity": effective_sensitivity,
                "acl_source": {"allowed_roles": [], "allowed_groups": [], "allowed_users": [], "denied_users": []},
            },
            idempotency_key=idempotency_key,
        )

        return document, job

    def _move_file_to_document(self, tenant_id: UUID, document_id: UUID, temp_path: Path) -> Path:
        dest_path = storage_service.generate_storage_path(tenant_id, document_id, temp_path.name)
        if dest_path != temp_path:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path.rename(dest_path)
        return dest_path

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
        documents, total = await self.doc_repo.list_by_tenant(tenant_id, skip, limit, folder_id, status)

        if user_id:
            authorized_docs = []
            for doc in documents:
                folder = None
                if doc.folder_id:
                    folder = await self.db.get(Folder, doc.folder_id)
                authorized = await self._authorize_document_access(user_id, doc, folder)
                if authorized:
                    authorized_docs.append(doc)
            return authorized_docs, len(authorized_docs)

        return documents, total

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

        return await self.doc_repo.update(document, title, folder_id, effective_sensitivity)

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

        await self.doc_repo.delete(document)
        storage_service.delete_file(tenant_id, document_id)
        from uuid import uuid4
        from app.services.audit import log_audit_event
        await log_audit_event(
            db=self.db,
            tenant_id=tenant_id,
            user_id=user_id,
            event_type="document.deleted",
            request_id=uuid4(),
            ip=None,
            metadata={"document_id": str(document_id), "filename": document.filename},
        )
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

        path = Path(document.storage_path)
        if not path.exists():
            return None

        return path, document.filename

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
        return job