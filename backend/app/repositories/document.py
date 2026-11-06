from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import select, func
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
    ) -> Document:
        document = Document(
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
        if title is not None:
            document.title = title
        if folder_id is not None:
            document.folder_id = folder_id
        if sensitivity is not None:
            document.sensitivity = sensitivity
        await self.db.flush()
        return document

    async def delete(self, document: Document) -> Document:
        document.status = DocumentStatus.deleted.value
        document.deleted_at = datetime.now(datetime.now().astimezone().tzinfo)
        await self.db.flush()
        return document

    async def list_by_tenant(
        self,
        tenant_id: UUID,
        skip: int = 0,
        limit: int = 50,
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

        stmt = stmt.order_by(Document.created_at.desc()).offset(skip).limit(limit)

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
        from sqlalchemy import text
        now = datetime.now(datetime.now().astimezone().tzinfo)
        lease_expires = now.replace(microsecond=0)  # Simplified
        lease_expires = now.__add__(__import__("datetime").timedelta(seconds=lease_seconds))

        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.tenant_id == tenant_id,
                IngestionJob.status == JobStatus.queued.value,
                IngestionJob.deleted_at.is_(None) if hasattr(IngestionJob, 'deleted_at') else True,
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
        if error:
            job.last_error = error
        if status in (JobStatus.completed.value, JobStatus.failed.value):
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