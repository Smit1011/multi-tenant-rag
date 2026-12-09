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

from sqlalchemy import delete, func, literal_column, select, update

from app.core.config import get_settings
from app.db.session import (
    async_session_factory,
    check_db_connection,
    get_platform_session_factory,
    set_tenant_context,
)
from app.models.chunk import Chunk, EmbeddingMeta
from app.models.document import Document, DocumentStatus
from app.models.job import IngestionJob, JobStatus
from app.models.tenant import Tenant, TenantStatus
from app.models.user import User
from app.repositories.document import IngestionJobRepository
from app.services.email import EmailService
from app.services.email_provider import get_email_provider
from app.services.policy import build_document_acl_metadata
from app.services.storage import LocalStorageBackend, StorageBackend, storage_service

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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

        existing_pending = (
            await db.execute(
                select(Chunk)
                .where(
                    Chunk.document_id == job.document_id,
                    Chunk.tenant_id == effective_tenant_id,
                    Chunk.is_parent.is_(False),
                    Chunk.embedding.is_(None),
                )
                .order_by(Chunk.chunk_index)
            )
        ).scalars().all()

        if existing_pending:
            logger.info(
                f"Resuming {len(existing_pending)} pending child chunks for document {job.document_id}"
            )
            await _embed_pending_children(db, job, doc, existing_pending)
        else:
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
                    doc_title=doc.title,
                    embed_now=False,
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
                doc_title=doc.title,
            )

            pending_children = (
                await db.execute(
                    select(Chunk)
                    .where(
                        Chunk.document_id == job.document_id,
                        Chunk.tenant_id == effective_tenant_id,
                        Chunk.is_parent.is_(False),
                        Chunk.embedding.is_(None),
                    )
                    .order_by(Chunk.chunk_index)
                )
            ).scalars().all()

            if pending_children:
                await _embed_pending_children(db, job, doc, pending_children)

        await db.execute(
            update(Document)
            .where(Document.id == job.document_id, Document.tenant_id == effective_tenant_id)
            .values(status=DocumentStatus.ready.value)
        )
        await db.flush()

        await job_repo.update_status(job, JobStatus.completed.value)
        logger.info(f"Job {job_id} completed successfully")

        if doc.batch_id is not None:
            await _maybe_notify_batch_complete(db, effective_tenant_id, doc.batch_id, doc.owner_id)

    except Exception as e:
        logger.exception(f"Job {job_id} failed: {e}")
        await db.rollback()
        await db.begin()
        await set_tenant_context(db, effective_tenant_id)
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


async def _embed_pending_children(db, job: IngestionJob, doc: Document, pending_children: list[Chunk]) -> None:
    """Embed pending child chunks in batches of 8 and flush/commit progress per batch."""
    from rag.ingestion.embedder import Embedder
    from rag.ingestion.handler import EMBED_BATCH_SIZE, build_contextual_embed_text, embed_batch_async

    embedder = Embedder()
    total_children = (
        await db.execute(
            select(func.count(Chunk.id)).where(
                Chunk.document_id == doc.id,
                Chunk.tenant_id == doc.tenant_id,
                Chunk.is_parent.is_(False),
            )
        )
    ).scalar_one()
    already_embedded = total_children - len(pending_children)

    for start in range(0, len(pending_children), EMBED_BATCH_SIZE):
        batch = pending_children[start : start + EMBED_BATCH_SIZE]
        texts = [
            build_contextual_embed_text(doc.title, c.section or "", c.content) for c in batch
        ]
        vectors = await embed_batch_async(embedder, texts)
        for chunk_obj, vec in zip(batch, vectors):
            chunk_obj.embedding = vec

        already_embedded += len(batch)
        payload = dict(job.payload or {})
        payload["total_chunks"] = int(total_children)
        payload["embedded_chunks"] = int(already_embedded)
        job.payload = payload
        await db.commit()
        await set_tenant_context(db, doc.tenant_id)
        logger.info(
            f"Document {doc.id}: embedded {already_embedded}/{total_children} child chunks"
        )


async def _maybe_notify_batch_complete(db, tenant_id: UUID, batch_id: UUID, owner_id: UUID) -> None:
    """Send one SMTP notification when all documents in a dataset batch have finished."""
    remaining = (
        await db.execute(
            select(func.count(Document.id)).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
                Document.status.in_(
                    [
                        DocumentStatus.uploaded.value,
                        DocumentStatus.pending.value,
                        DocumentStatus.processing.value,
                    ]
                ),
            )
        )
    ).scalar_one()
    if remaining > 0:
        return

    ready_count = (
        await db.execute(
            select(func.count(Document.id)).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
                Document.status == DocumentStatus.ready.value,
            )
        )
    ).scalar_one()
    failed_count = (
        await db.execute(
            select(func.count(Document.id)).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
                Document.status == DocumentStatus.failed.value,
            )
        )
    ).scalar_one()

    user = await db.get(User, owner_id)
    if not user or not user.email:
        return

    try:
        email_svc = EmailService(get_email_provider(), settings.smtp_from_email)
        await email_svc.send_ingestion_complete(
            to=user.email,
            batch_id=str(batch_id),
            ready_count=int(ready_count),
            failed_count=int(failed_count),
        )
        logger.info(f"Sent batch completion email for batch {batch_id} to {user.email}")
    except Exception as exc:
        logger.warning(f"Failed to send batch completion email for {batch_id}: {exc}")


async def call_rag_handler(
    document_id: str,
    tenant_id: str,
    storage_path: str,
    mime_type: str,
    sensitivity: int,
    acl_source: dict,
    doc_title: str = "",
    embed_now: bool = True,
) -> dict:
    from rag.ingestion.embedder import Embedder
    from rag.ingestion.handler import EMBED_BATCH_SIZE, build_parent_child_chunks, embed_batch_async

    logger.info(f"Calling RAG handler for document {document_id}")
    parents, children = await asyncio.to_thread(
        build_parent_child_chunks,
        storage_path,
        mime_type,
        doc_title or Path(storage_path).name,
        sensitivity,
        acl_source,
    )

    if embed_now and children:
        embedder = Embedder()
        for start in range(0, len(children), EMBED_BATCH_SIZE):
            batch = children[start : start + EMBED_BATCH_SIZE]
            vectors = await embed_batch_async(embedder, [c["embed_text"] for c in batch])
            for item, vec in zip(batch, vectors):
                item["embedding"] = vec

    return {
        "chunks": [*parents, *children],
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
    doc_title: str = "",
) -> None:
    # Idempotent retry/reprocess: remove any prior chunks for this document in the tenant
    await db.execute(
        delete(Chunk).where(
            Chunk.document_id == document_id,
            Chunk.tenant_id == tenant_id,
        )
    )

    inherited_acl = acl_source or {}
    parent_chunks_data = [c for c in chunks_result["chunks"] if c.get("is_parent")]
    child_chunks_data = [c for c in chunks_result["chunks"] if not c.get("is_parent")]

    def _build_chunk_row(chunk_data: dict, parent_uuid: Optional[UUID] = None) -> Chunk:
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
        section_text = chunk_data.get("section") or ""
        tsv_expr = None
        if not chunk_data.get("is_parent"):
            tsv_expr = (
                func.setweight(func.to_tsvector("english", doc_title or ""), literal_column("'A'"))
                .op("||")(func.setweight(func.to_tsvector("english", section_text), literal_column("'B'")))
                .op("||")(func.setweight(func.to_tsvector("english", chunk_data["content"]), literal_column("'C'")))
            )

        return Chunk(
            document_id=document_id,
            tenant_id=tenant_id,
            chunk_index=chunk_data["chunk_index"],
            page=chunk_data.get("page"),
            section=chunk_data.get("section"),
            content=chunk_data["content"],
            content_hash=chunk_data["content_hash"],
            embedding=chunk_data.get("embedding"),
            parent_id=parent_uuid,
            is_parent=bool(chunk_data.get("is_parent", False)),
            tsv=tsv_expr,
            allowed_roles=allowed_roles,
            allowed_groups=allowed_groups,
            allowed_users=allowed_users,
            denied_users=denied_users,
            sensitivity=effective_chunk_sensitivity,
            acl_version=acl_version,
        )

    parent_id_map: dict[int, UUID] = {}
    for p_data in parent_chunks_data:
        p_row = _build_chunk_row(p_data, parent_uuid=None)
        db.add(p_row)
        await db.flush()
        parent_id_map[p_data["chunk_index"]] = p_row.id

    for c_data in child_chunks_data:
        p_uuid = parent_id_map.get(c_data.get("parent_ref_index"))
        db.add(_build_chunk_row(c_data, parent_uuid=p_uuid))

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


SYSTEM_TENANT_ID = UUID("00000000-0000-0000-0000-000000000000")


async def get_active_tenant_ids() -> list[UUID]:
    """Discover active tenant IDs using the platform session."""
    platform_factory = get_platform_session_factory()
    async with platform_factory() as platform_db:
        stmt = select(Tenant.id).where(
            Tenant.status == TenantStatus.active,
            Tenant.deleted_at.is_(None),
            Tenant.id != SYSTEM_TENANT_ID,
        )
        result = await platform_db.execute(stmt)
        return [row[0] for row in result.all()]


async def process_next_tenant_job(tenant_id: UUID, worker_id: str = "worker-1") -> bool:
    """Claim and process one queued job strictly scoped to a single tenant RLS context."""
    async with async_session_factory() as db:
        await set_tenant_context(db, tenant_id)
        job_repo = IngestionJobRepository(db)
        job = await job_repo.claim_job(tenant_id=tenant_id, worker_id=worker_id)
        if not job:
            await db.rollback()
            return False
        await db.commit()
        await process_job(db, job.id, tenant_id=tenant_id)
        await db.commit()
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