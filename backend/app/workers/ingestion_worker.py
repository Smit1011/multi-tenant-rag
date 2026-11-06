from __future__ import annotations

import asyncio
import logging
import signal
import sys
from uuid import UUID

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.db.base import Base
from app.db.engine import engine
from app.db.session import async_session_factory
from app.models.document import Document, DocumentStatus
from app.models.job import IngestionJob, JobStatus
from app.repositories.document import IngestionJobRepository
from app.services.document import DocumentService

settings = get_settings()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

shutdown_requested = False


def signal_handler(signum, frame):
    global shutdown_requested
    logger.info(f"Received signal {signum}, shutting down gracefully...")
    shutdown_requested = True


async def process_job(db, job_id: UUID) -> None:
    job_repo = IngestionJobRepository(db)
    job = await job_repo.get_by_id(job_id)
    if not job:
        logger.warning(f"Job {job_id} not found")
        return

    doc_service = DocumentService(db)
    try:
        payload = job.payload
        storage_path = payload.get("storage_path")
        mime_type = payload.get("mime_type")
        sensitivity = payload.get("sensitivity", 0)
        acl_source = payload.get("acl_source", {})

        logger.info(f"Processing job {job_id} for document {job.document_id}")

        chunks_result = await call_rag_handler(
            document_id=str(job.document_id),
            tenant_id=str(job.tenant_id),
            storage_path=storage_path,
            mime_type=mime_type,
            sensitivity=sensitivity,
            acl_source=acl_source,
        )

        await persist_chunks(db, job.document_id, job.tenant_id, chunks_result)

        doc = await db.get(Document, job.document_id)
        if doc:
            doc.status = DocumentStatus.ready.value
            await db.flush()

        await job_repo.update_status(job, JobStatus.completed.value)
        logger.info(f"Job {job_id} completed successfully")

    except Exception as e:
        logger.exception(f"Job {job_id} failed: {e}")
        job = await job_repo.get_by_id(job_id)
        if job:
            job.attempts += 1
            if job.attempts >= job.max_attempts:
                await job_repo.update_status(job, JobStatus.failed.value, str(e))
                doc = await db.get(Document, job.document_id)
                if doc:
                    doc.status = DocumentStatus.failed.value
                    await db.flush()
            else:
                await job_repo.update_status(job, JobStatus.queued.value, str(e))
        raise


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
                "allowed_roles": [],
                "allowed_groups": [],
                "allowed_users": [],
                "denied_users": [],
                "sensitivity": 0,
            }
        ],
        "embedding_model": "Qwen3-Embedding-4B",
    }


async def persist_chunks(db, document_id: UUID, tenant_id: UUID, chunks_result: dict) -> None:
    from app.models.chunk import Chunk, EmbeddingMeta

    for chunk_data in chunks_result["chunks"]:
        chunk = Chunk(
            document_id=document_id,
            tenant_id=tenant_id,
            chunk_index=chunk_data["chunk_index"],
            page=chunk_data.get("page"),
            section=chunk_data.get("section"),
            content=chunk_data["content"],
            content_hash=chunk_data["content_hash"],
            embedding=chunk_data["embedding"],
            allowed_roles=chunk_data.get("allowed_roles", []),
            allowed_groups=chunk_data.get("allowed_groups", []),
            allowed_users=chunk_data.get("allowed_users", []),
            denied_users=chunk_data.get("denied_users", []),
            sensitivity=chunk_data.get("sensitivity", 0),
            acl_version=1,
        )
        db.add(chunk)

    embedding_meta = EmbeddingMeta(
        model=chunks_result["embedding_model"],
        dimension=2560,
        metric="cosine",
        precision="float32",
    )
    db.add(embedding_meta)
    await db.flush()


async def worker_loop() -> None:
    logger.info("Starting ingestion worker...")
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    while not shutdown_requested:
        try:
            async with async_session_factory() as db:
                job_repo = IngestionJobRepository(db)
                job = await job_repo.claim_job(
                    tenant_id=UUID("00000000-0000-0000-0000-000000000000"),
                    worker_id="worker-1",
                )
                if job:
                    await process_job(db, job.id)
                else:
                    await asyncio.sleep(5)
        except Exception as e:
            logger.exception(f"Worker loop error: {e}")
            await asyncio.sleep(10)

    logger.info("Worker shutting down...")


if __name__ == "__main__":
    asyncio.run(worker_loop())