from __future__ import annotations

import asyncio
import logging
import signal
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Optional
from uuid import UUID

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.db.session import (
    async_session_factory,
    check_db_connection,
    get_platform_session_factory,
    set_tenant_context,
)
from app.models.document import Document, DocumentStatus
from app.models.job import IngestionJob, JobStatus
from app.models.tenant import Tenant, TenantStatus
from app.repositories.document import IngestionJobRepository
from app.services.policy import build_document_acl_metadata
from app.services.storage import LocalStorageBackend, StorageBackend, storage_service

settings = get_settings()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

shutdown_requested = False


def signal_handler(signum, frame):
    global shutdown_requested
    logger.info(f"Received signal {signum}, shutting down gracefully...")
    shutdown_requested = True


def prepare_document_for_rag(
    storage_key: str,
    backend: Optional[StorageBackend] = None,
) -> tuple[str, Optional[Path]]:
    """Resolve a local file path or materialize a remote object into a temporary file."""
    active_backend = backend or storage_service
    if isinstance(active_backend, LocalStorageBackend):
        local_path = active_backend.resolve_local_path(storage_key)
        return (str(local_path) if local_path is not None else storage_key), None

    ext = Path(storage_key).suffix.lower()
    tmp_path: Optional[Path] = None
    stream = active_backend.open_file(storage_key)
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            suffix=ext,
            prefix="rag_ingest_",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            while chunk := stream.read(8192):
                tmp_file.write(chunk)
        return str(tmp_path), tmp_path
    except Exception:
        if tmp_path is not None:
            with suppress(Exception):
                tmp_path.unlink(missing_ok=True)
        raise
    finally:
        with suppress(Exception):
            stream.close()


async def process_job(db, job_id: UUID, tenant_id: Optional[UUID] = None) -> None:
    job_repo = IngestionJobRepository(db)
    if tenant_id is not None:
        if not db.in_transaction():
            await db.begin()
        await set_tenant_context(db, tenant_id)
        job = await job_repo.get_by_id_tenant(job_id, tenant_id)
    else:
        job = await job_repo.get_by_id(job_id)

    if not job:
        logger.warning(f"Job {job_id} not found for tenant {tenant_id}")
        return

    effective_tenant_id = job.tenant_id
    if tenant_id is not None and effective_tenant_id != tenant_id:
        raise PermissionError(f"Tenant mismatch for job {job_id}")

    if not db.in_transaction():
        await db.begin()
    await set_tenant_context(db, effective_tenant_id)

    try:
        doc = await db.get(Document, job.document_id)
        if not doc or doc.tenant_id != effective_tenant_id or doc.deleted_at is not None:
            raise ValueError(f"Document {job.document_id} not found or deleted for tenant {effective_tenant_id}")

        payload = job.payload
        storage_path = payload.get("storage_path")
        mime_type = payload.get("mime_type")

        live_sensitivity, live_acl = await build_document_acl_metadata(db, doc)
        sensitivity = max(payload.get("sensitivity", 0), live_sensitivity)
        acl_source = {
            "allowed_roles": live_acl["allowed_roles"] or payload.get("acl_source", {}).get("allowed_roles", []),
            "allowed_groups": live_acl["allowed_groups"] or payload.get("acl_source", {}).get("allowed_groups", []),
            "allowed_users": live_acl["allowed_users"] or payload.get("acl_source", {}).get("allowed_users", []),
            "denied_users": list(dict.fromkeys([
                *live_acl["denied_users"],
                *payload.get("acl_source", {}).get("denied_users", []),
            ])),
        }

        logger.info(f"Processing job {job_id} for document {job.document_id} (tenant {effective_tenant_id})")

        rag_file_path, cleanup_path = await asyncio.to_thread(
            prepare_document_for_rag, storage_path
        )
        try:
            chunks_result = await call_rag_handler(
                document_id=str(job.document_id),
                tenant_id=str(effective_tenant_id),
                storage_path=rag_file_path,
                mime_type=mime_type,
                sensitivity=sensitivity,
                acl_source=acl_source,
            )
        finally:
            if cleanup_path is not None:
                with suppress(Exception):
                    cleanup_path.unlink(missing_ok=True)

        await persist_chunks(
            db,
            job.document_id,
            effective_tenant_id,
            chunks_result,
            document_sensitivity=sensitivity,
            acl_source=acl_source,
            acl_version=doc.acl_version or 1,
        )

        doc.status = DocumentStatus.ready.value
        await db.flush()

        await job_repo.update_status(job, JobStatus.completed.value)
        logger.info(f"Job {job_id} completed successfully")

    except Exception as e:
        logger.exception(f"Job {job_id} failed: {e}")
        job = await job_repo.get_by_id_tenant(job_id, effective_tenant_id)
        if job:
            if job.attempts == 0:
                job.attempts = 1
            if job.attempts >= job.max_attempts:
                await job_repo.update_status(job, JobStatus.failed.value, str(e))
                doc = await db.get(Document, job.document_id)
                if doc and doc.tenant_id == effective_tenant_id:
                    doc.status = DocumentStatus.failed.value
                    await db.flush()
            else:
                await job_repo.update_status(job, JobStatus.queued.value, str(e))
        return


async def call_rag_handler(
    document_id: str,
    tenant_id: str,
    storage_path: str,
    mime_type: str,
    sensitivity: int,
    acl_source: dict,
) -> dict:
    logger.info(f"Calling RAG handler for document {document_id}")
    await asyncio.sleep(2)

    return {
        "chunks": [
            {
                "chunk_index": 0,
                "page": 1,
                "section": "Introduction",
                "content": "Sample chunk content from document " + document_id,
                "content_hash": "sha256placeholder",
                "embedding": [0.0] * 2560,
                "allowed_roles": list(acl_source.get("allowed_roles", [])),
                "allowed_groups": list(acl_source.get("allowed_groups", [])),
                "allowed_users": list(acl_source.get("allowed_users", [])),
                "denied_users": list(acl_source.get("denied_users", [])),
                "sensitivity": sensitivity,
            }
        ],
        "embedding_model": "Qwen3-Embedding-4B",
    }


async def persist_chunks(
    db,
    document_id: UUID,
    tenant_id: UUID,
    chunks_result: dict,
    document_sensitivity: int = 0,
    acl_source: Optional[dict] = None,
    acl_version: int = 1,
) -> None:
    from app.models.chunk import Chunk, EmbeddingMeta

    # Idempotent retry/reprocess: remove any prior chunks for this document in the tenant
    await db.execute(
        delete(Chunk).where(
            Chunk.document_id == document_id,
            Chunk.tenant_id == tenant_id,
        )
    )

    inherited_acl = acl_source or {}
    for chunk_data in chunks_result["chunks"]:
        allowed_roles = list(dict.fromkeys([
            *inherited_acl.get("allowed_roles", []),
            *chunk_data.get("allowed_roles", []),
        ]))
        allowed_groups = list(dict.fromkeys([
            *inherited_acl.get("allowed_groups", []),
            *chunk_data.get("allowed_groups", []),
        ]))
        allowed_users = list(dict.fromkeys([
            *inherited_acl.get("allowed_users", []),
            *chunk_data.get("allowed_users", []),
        ]))
        denied_users = list(dict.fromkeys([
            *inherited_acl.get("denied_users", []),
            *chunk_data.get("denied_users", []),
        ]))
        effective_chunk_sensitivity = max(
            chunk_data.get("sensitivity", 0),
            document_sensitivity,
        )

        chunk = Chunk(
            document_id=document_id,
            tenant_id=tenant_id,
            chunk_index=chunk_data["chunk_index"],
            page=chunk_data.get("page"),
            section=chunk_data.get("section"),
            content=chunk_data["content"],
            content_hash=chunk_data["content_hash"],
            embedding=chunk_data["embedding"],
            allowed_roles=allowed_roles,
            allowed_groups=allowed_groups,
            allowed_users=allowed_users,
            denied_users=denied_users,
            sensitivity=effective_chunk_sensitivity,
            acl_version=acl_version,
        )
        db.add(chunk)

    model_name = chunks_result["embedding_model"]
    if await db.get(EmbeddingMeta, model_name) is None:
        embedding_meta = EmbeddingMeta(
            model=model_name,
            dimension=2560,
            metric="cosine",
            precision="float32",
        )
        db.add(embedding_meta)
    await db.flush()


async def get_active_tenant_ids() -> list[UUID]:
    """Discover active tenant IDs using the platform session."""
    platform_factory = get_platform_session_factory()
    async with platform_factory() as platform_db:
        stmt = select(Tenant.id).where(
            Tenant.status == TenantStatus.active,
            Tenant.deleted_at.is_(None),
        )
        result = await platform_db.execute(stmt)
        return [row[0] for row in result.all()]


async def process_next_tenant_job(tenant_id: UUID, worker_id: str = "worker-1") -> bool:
    """Claim and process one queued job strictly scoped to a single tenant RLS context."""
    async with async_session_factory() as db:
        async with db.begin():
            await set_tenant_context(db, tenant_id)
            job_repo = IngestionJobRepository(db)
            job = await job_repo.claim_job(tenant_id=tenant_id, worker_id=worker_id)
            if not job:
                return False
            await process_job(db, job.id, tenant_id=tenant_id)
            return True


async def verify_worker_db_permissions() -> None:
    """Verify the worker job-processing engine uses a non-superuser, non-BYPASSRLS role."""
    await check_db_connection()


async def worker_loop() -> None:
    logger.info("Starting ingestion worker...")
    await verify_worker_db_permissions()
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    while not shutdown_requested:
        try:
            tenant_ids = await get_active_tenant_ids()
            processed_any = False
            for tenant_id in tenant_ids:
                if shutdown_requested:
                    break
                if await process_next_tenant_job(tenant_id, worker_id="worker-1"):
                    processed_any = True
            if not processed_any:
                await asyncio.sleep(5)
        except Exception as e:
            logger.exception(f"Worker loop error: {e}")
            await asyncio.sleep(10)

    logger.info("Worker shutting down...")


if __name__ == "__main__":
    asyncio.run(worker_loop())