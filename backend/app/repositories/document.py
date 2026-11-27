from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentACL, DocumentStatus
from app.models.chunk import Chunk
from app.models.job import IngestionJob, JobStatus


class DocumentRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, document_id: UUID) -> Optional[Document]:
        return await self.db.get(Document, document_id)

    async def get_by_id_tenant(self, document_id: UUID, tenant_id: UUID, include_deleted: bool = False) -> Optional[Document]:
        stmt = select(Document).where(
            Document.id == document_id,
            Document.tenant_id == tenant_id,
        )
        if not include_deleted:
            stmt = stmt.where(Document.deleted_at.is_(None))
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        tenant_id: UUID,
        owner_id: UUID,
        title: str,
        filename: str,
        mime_type: str,
        size_bytes: int,
        sha256: str,
        storage_path: str,
        sensitivity: int = 0,
        folder_id: Optional[UUID] = None,
        document_id: Optional[UUID] = None,
    ) -> Document:
        document = Document(
            id=document_id,
            tenant_id=tenant_id,
            folder_id=folder_id,
            title=title,
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            sha256=sha256,
            storage_path=storage_path,
            sensitivity=sensitivity,
            owner_id=owner_id,
            status=DocumentStatus.pending.value,
        )
        self.db.add(document)
        await self.db.flush()
        return document

    async def update_status(self, document: Document, status: str) -> Document:
        document.status = status
        await self.db.flush()
        return document

    async def update(
        self,
        document: Document,
        title: Optional[str] = None,
        folder_id: Optional[UUID] = None,
        sensitivity: Optional[int] = None,
    ) -> Document:
        acl_relevant_change = False
        if title is not None:
            document.title = title
        if folder_id is not None and folder_id != document.folder_id:
            document.folder_id = folder_id
            acl_relevant_change = True
        if sensitivity is not None and sensitivity != document.sensitivity:
            document.sensitivity = sensitivity
            acl_relevant_change = True
        if acl_relevant_change:
            document.acl_version = (document.acl_version or 1) + 1
            from app.services.policy import invalidate_document_acl_cache
            invalidate_document_acl_cache(document.tenant_id, document.id)
        await self.db.flush()
        return document

    async def delete(self, document: Document) -> Document:
        # 1. Purge chunks and vector embeddings for this document
        await self.db.execute(
            delete(Chunk).where(
                Chunk.document_id == document.id,
                Chunk.tenant_id == document.tenant_id,
            )
        )
        # 2. Purge document ACL entries
        await self.db.execute(
            delete(DocumentACL).where(
                DocumentACL.document_id == document.id,
                DocumentACL.tenant_id == document.tenant_id,
            )
        )
        # 3. Cancel any queued/processing ingestion jobs
        await self.db.execute(
            update(IngestionJob)
            .where(
                IngestionJob.document_id == document.id,
                IngestionJob.tenant_id == document.tenant_id,
                IngestionJob.status.in_([JobStatus.queued.value, JobStatus.processing.value]),
            )
            .values(status=JobStatus.cancelled.value, lease_expires_at=None)
        )
        # 4. Soft-delete the document record for auditability
        document.status = DocumentStatus.deleted.value
        document.deleted_at = datetime.now(timezone.utc)
        document.acl_version = (document.acl_version or 1) + 1
        from app.services.policy import invalidate_document_acl_cache
        invalidate_document_acl_cache(document.tenant_id, document.id)
        await self.db.flush()
        return document

    async def list_by_tenant(
        self,
        tenant_id: UUID,
        skip: int = 0,
        limit: Optional[int] = 50,
        folder_id: Optional[UUID] = None,
        status: Optional[str] = None,
    ) -> tuple[list[Document], int]:
        stmt = select(Document).where(
            Document.tenant_id == tenant_id,
            Document.deleted_at.is_(None),
        )
        if folder_id:
            stmt = stmt.where(Document.folder_id == folder_id)
        if status:
            stmt = stmt.where(Document.status == status)

        stmt = stmt.order_by(Document.created_at.desc())
        if limit is not None:
            stmt = stmt.offset(skip).limit(limit)

        count_stmt = select(func.count()).select_from(Document).where(
            Document.tenant_id == tenant_id,
            Document.deleted_at.is_(None),
        )
        if folder_id:
            count_stmt = count_stmt.where(Document.folder_id == folder_id)
        if status:
            count_stmt = count_stmt.where(Document.status == status)

        result = await self.db.execute(stmt)
        documents = result.scalars().all()

        count_result = await self.db.execute(count_stmt)
        total = count_result.scalar_one()

        return list(documents), total

    async def get_chunks_count(self, document_id: UUID) -> int:
        stmt = select(func.count()).select_from(Chunk).where(Chunk.document_id == document_id)
        result = await self.db.execute(stmt)
        return result.scalar_one()

    async def get_latest_job(self, document_id: UUID) -> Optional[IngestionJob]:
        stmt = (
            select(IngestionJob)
            .where(IngestionJob.document_id == document_id)
            .order_by(IngestionJob.created_at.desc())
            .limit(1)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def create_acl(
        self,
        document_id: UUID,
        tenant_id: UUID,
        principal_type: str,
        principal_id: UUID,
        permission: str = "allow",
    ) -> DocumentACL:
        acl = DocumentACL(
            document_id=document_id,
            tenant_id=tenant_id,
            principal_type=principal_type,
            principal_id=principal_id,
            permission=permission,
        )
        self.db.add(acl)
        await self.db.flush()
        return acl

    async def list_acl(self, document_id: UUID) -> list[DocumentACL]:
        stmt = select(DocumentACL).where(DocumentACL.document_id == document_id)
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def delete_acl(self, acl: DocumentACL) -> None:
        await self.db.delete(acl)
        await self.db.flush()


class IngestionJobRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, job_id: UUID) -> Optional[IngestionJob]:
        return await self.db.get(IngestionJob, job_id)

    async def get_by_id_tenant(self, job_id: UUID, tenant_id: UUID) -> Optional[IngestionJob]:
        stmt = select(IngestionJob).where(
            IngestionJob.id == job_id,
            IngestionJob.tenant_id == tenant_id,
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def claim_job(
        self,
        tenant_id: UUID,
        worker_id: str,
        lease_seconds: int = 300,
    ) -> Optional[IngestionJob]:
        if tenant_id == UUID("00000000-0000-0000-0000-000000000000"):
            raise ValueError("Cannot claim ingestion jobs with SYSTEM_TENANT_ID")

        now = datetime.now(timezone.utc)
        lease_expires = now + timedelta(seconds=lease_seconds)

        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.tenant_id == tenant_id,
                IngestionJob.attempts < IngestionJob.max_attempts,
                or_(
                    IngestionJob.status == JobStatus.queued.value,
                    and_(
                        IngestionJob.status == JobStatus.processing.value,
                        IngestionJob.lease_expires_at < now,
                    ),
                ),
            )
            .order_by(IngestionJob.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        result = await self.db.execute(stmt)
        job = result.scalars().first()
        if job:
            job.status = JobStatus.processing.value
            job.attempts += 1
            job.lease_expires_at = lease_expires
            await self.db.flush()
        return job

    async def update_status(
        self,
        job: IngestionJob,
        status: str,
        error: Optional[str] = None,
    ) -> IngestionJob:
        job.status = status
        if error is not None:
            job.last_error = error[:2000]
        if status in (JobStatus.completed.value, JobStatus.failed.value, JobStatus.queued.value):
            job.lease_expires_at = None
        await self.db.flush()
        return job

    async def create(
        self,
        document_id: UUID,
        tenant_id: UUID,
        payload: dict,
        idempotency_key: str,
    ) -> IngestionJob:
        job = IngestionJob(
            document_id=document_id,
            tenant_id=tenant_id,
            payload=payload,
            idempotency_key=idempotency_key,
        )
        self.db.add(job)
        await self.db.flush()
        return job