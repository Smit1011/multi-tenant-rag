from __future__ import annotations

from io import BytesIO
import hashlib
import json
import mimetypes
from pathlib import Path
from typing import Optional
from uuid import UUID, uuid4
import zipfile

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SYSTEM_TENANT_ID, get_current_user, get_db
from app.models.document import ACLPermission, ACLPrincipalType, Document, DocumentACL, DocumentStatus
from app.models.folder import Folder
from app.models.group import Group
from app.models.job import IngestionJob, JobStatus
from app.schemas.document import (
    DocumentListResponse,
    DocumentReprocessRequest,
    DocumentResponse,
    DocumentStatusResponse,
    DocumentUpdateRequest,
)
from app.services.document import DocumentService
from app.services.storage import StorageError, storage_service

router = APIRouter(prefix="/documents", tags=["documents"])


def _require_tenant_user(current_user: dict) -> tuple[UUID, UUID]:
    """Ensure caller belongs to a real tenant and has an active membership."""
    tenant_raw = current_user.get("tenant_id", "")
    try:
        tenant_id = UUID(str(tenant_raw))
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superadmin or invalid tenant cannot access tenant documents directly",
        )
    if tenant_id == SYSTEM_TENANT_ID:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superadmin cannot access tenant documents directly",
        )
    if current_user.get("membership_status") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive tenant membership cannot access documents",
        )
    return tenant_id, UUID(current_user["sub"])


def _require_tenant_admin(current_user: dict) -> tuple[UUID, UUID]:
    """Ensure caller is an active tenant admin."""
    tenant_id, user_id = _require_tenant_user(current_user)
    if not any(r in ("admin", "owner") for r in current_user.get("roles", [])):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant admins can modify documents",
        )
    return tenant_id, user_id


@router.post("", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    folder_id: Optional[UUID] = Query(None),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    tenant_id, owner_id = _require_tenant_admin(current_user)

    mime_type = file.content_type or ""
    file_content = await file.read()

    from io import BytesIO
    file_obj = BytesIO(file_content)
    file_obj.seek(0)

    service = DocumentService(db)
    try:
        document, job = await service.create_document(
            tenant_id=tenant_id,
            owner_id=owner_id,
            file_obj=file_obj,
            filename=file.filename or "unknown",
            mime_type=mime_type,
            size_bytes=len(file_content),
            folder_id=folder_id,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except StorageError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Upload failed: {str(e)}",
        )

    # Refresh document to ensure all attributes are loaded
    await db.refresh(document)

    return DocumentResponse(
        id=document.id,
        tenant_id=document.tenant_id,
        folder_id=document.folder_id,
        title=document.title,
        filename=document.filename,
        mime_type=document.mime_type,
        size_bytes=document.size_bytes,
        sha256=document.sha256,
        sensitivity=document.sensitivity,
        owner_id=document.owner_id,
        status=document.status,
        acl_version=document.acl_version,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


_EXT_TO_MIME = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
}


@router.post("/datasets/upload", status_code=status.HTTP_201_CREATED)
async def upload_dataset_zip(
    zip_file: UploadFile = File(...),
    acl_map_file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Upload and unzip a dataset archive + acl_map.json without starting ingestion yet."""
    tenant_id, owner_id = _require_tenant_admin(current_user)

    raw_acl = await acl_map_file.read()
    try:
        acl_data = json.loads(raw_acl.decode("utf-8"))
        if not isinstance(acl_data, dict):
            raise ValueError("acl_map.json must be a JSON object")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid acl_map.json: {exc}",
        )

    raw_zip = await zip_file.read()
    batch_id = uuid4()
    uploaded_count = 0

    existing_groups = (
        await db.execute(
            select(Group).where(Group.tenant_id == tenant_id, Group.deleted_at.is_(None))
        )
    ).scalars().all()
    group_by_name = {g.name.lower(): g for g in existing_groups}

    existing_folders = (
        await db.execute(
            select(Folder).where(Folder.tenant_id == tenant_id, Folder.deleted_at.is_(None))
        )
    ).scalars().all()
    folder_by_name = {f.name.lower(): f for f in existing_folders}

    try:
        zf = zipfile.ZipFile(BytesIO(raw_zip))
    except zipfile.BadZipFile:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid .zip file")

    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/").lstrip("/")
            if not raw_name or ".." in raw_name.split("/") or raw_name.startswith("__MACOSX"):
                continue

            ext = Path(raw_name).suffix.lower()
            mime_type = _EXT_TO_MIME.get(ext) or mimetypes.guess_type(raw_name)[0]
            if ext not in _EXT_TO_MIME:
                continue

            file_bytes = zf.read(info.filename)
            if not file_bytes:
                continue

            # Match ACL entry by full rel path or path stripped of top-level folder
            parts = raw_name.split("/")
            candidates = [raw_name]
            if len(parts) > 1:
                candidates.append("/".join(parts[1:]))
            acl_entry = None
            for cand in candidates:
                if cand in acl_data:
                    acl_entry = acl_data[cand]
                    break
            sensitivity = (
                int(acl_entry.get("sensitivity", 0))
                if isinstance(acl_entry, dict)
                else int(acl_entry or 0)
            )
            sensitivity = max(0, min(3, sensitivity))

            dept_name = parts[1] if len(parts) > 2 else (parts[0] if len(parts) > 1 else "general")
            dept_key = dept_name.lower()
            folder = folder_by_name.get(dept_key)
            if folder is None:
                folder = Folder(
                    tenant_id=tenant_id,
                    name=dept_name,
                    path=f"/{dept_name}",
                    sensitivity=0,
                    created_by=owner_id,
                )
                db.add(folder)
                await db.flush()
                folder_by_name[dept_key] = folder

            doc_id = uuid4()
            storage_key, saved_size, sha256 = storage_service.save_file(
                tenant_id=tenant_id,
                document_id=doc_id,
                file_obj=BytesIO(file_bytes),
                filename=Path(raw_name).name,
                mime_type=mime_type or "text/plain",
            )

            doc = Document(
                id=doc_id,
                tenant_id=tenant_id,
                folder_id=folder.id,
                title=Path(raw_name).stem,
                filename=Path(raw_name).name,
                mime_type=mime_type or "application/octet-stream",
                size_bytes=saved_size,
                sha256=sha256,
                storage_path=storage_key,
                sensitivity=sensitivity,
                owner_id=owner_id,
                status=DocumentStatus.uploaded.value,
                batch_id=batch_id,
            )
            db.add(doc)
            await db.flush()

            if sensitivity == 0:
                for grp in group_by_name.values():
                    db.add(
                        DocumentACL(
                            document_id=doc.id,
                            tenant_id=tenant_id,
                            principal_type=ACLPrincipalType.group.value,
                            principal_id=grp.id,
                            permission=ACLPermission.allow.value,
                        )
                    )
            else:
                grp = group_by_name.get(dept_key)
                if grp is None:
                    grp = Group(tenant_id=tenant_id, name=dept_name, description=f"{dept_name} department")
                    db.add(grp)
                    await db.flush()
                    group_by_name[dept_key] = grp
                db.add(
                    DocumentACL(
                        document_id=doc.id,
                        tenant_id=tenant_id,
                        principal_type=ACLPrincipalType.group.value,
                        principal_id=grp.id,
                        permission=ACLPermission.allow.value,
                    )
                )

            uploaded_count += 1

    await db.flush()
    return {"batch_id": str(batch_id), "status": "uploaded", "total_files": uploaded_count}


@router.post("/batches/{batch_id}/run", status_code=status.HTTP_202_ACCEPTED)
async def run_ingestion_batch(
    batch_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Enqueue ingestion jobs for all uploaded documents in a batch."""
    tenant_id, _ = _require_tenant_admin(current_user)

    docs = (
        await db.execute(
            select(Document).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
                Document.status.in_([DocumentStatus.uploaded.value, DocumentStatus.failed.value]),
            )
        )
    ).scalars().all()

    if not docs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No uploaded documents found for this batch",
        )

    for doc in docs:
        doc.status = DocumentStatus.pending.value
        job = IngestionJob(
            document_id=doc.id,
            tenant_id=tenant_id,
            status=JobStatus.queued.value,
            idempotency_key=f"batch:{batch_id}:{doc.id}:{uuid4().hex[:8]}",
            payload={
                "storage_path": doc.storage_path,
                "mime_type": doc.mime_type,
                "sensitivity": doc.sensitivity,
                "acl_source": {},
            },
        )
        db.add(job)

    await db.flush()
    return {"batch_id": str(batch_id), "status": "queued"}


@router.get("/batches/{batch_id}/status")
async def get_ingestion_batch_status(
    batch_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return percentage-only embedding/ingestion progress for a batch."""
    tenant_id, _ = _require_tenant_user(current_user)

    docs = (
        await db.execute(
            select(Document).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
            )
        )
    ).scalars().all()

    if not docs:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")

    doc_ids = [d.id for d in docs]
    jobs = (
        await db.execute(
            select(IngestionJob).where(
                IngestionJob.tenant_id == tenant_id,
                IngestionJob.document_id.in_(doc_ids),
            )
        )
    ).scalars().all()
    latest_job_by_doc = {j.document_id: j for j in jobs}

    total_docs = len(docs)
    doc_progress_sum = 0.0
    any_processing = False
    any_failed = False

    for doc in docs:
        if doc.status == DocumentStatus.ready.value:
            doc_progress_sum += 1.0
        elif doc.status == DocumentStatus.failed.value:
            doc_progress_sum += 1.0
            any_failed = True
        elif doc.status in (DocumentStatus.pending.value, DocumentStatus.processing.value):
            any_processing = True
            job = latest_job_by_doc.get(doc.id)
            if job and job.payload:
                tot = job.payload.get("total_chunks") or 0
                emb = job.payload.get("embedded_chunks") or 0
                if tot > 0:
                    doc_progress_sum += min(1.0, emb / tot)

    percent = int(round((doc_progress_sum / max(total_docs, 1)) * 100))
    if all(d.status == DocumentStatus.uploaded.value for d in docs):
        batch_status = "uploaded"
    elif any_processing:
        batch_status = "processing"
    elif any_failed:
        batch_status = "completed_with_errors"
    else:
        batch_status = "completed"
        percent = 100

    return {"batch_id": str(batch_id), "status": batch_status, "percent": percent}


@router.get("", response_model=DocumentListResponse)
async def list_documents(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    folder_id: Optional[UUID] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentListResponse:
    tenant_id, user_id = _require_tenant_user(current_user)
    service = DocumentService(db)
    documents, total = await service.list_documents(
        tenant_id=tenant_id,
        skip=skip,
        limit=limit,
        folder_id=folder_id,
        status=status_filter,
        user_id=user_id,
    )

    return DocumentListResponse(
        documents=[
            DocumentResponse(
                id=d.id,
                tenant_id=d.tenant_id,
                folder_id=d.folder_id,
                title=d.title,
                filename=d.filename,
                mime_type=d.mime_type,
                size_bytes=d.size_bytes,
                sha256=d.sha256,
                sensitivity=d.sensitivity,
                owner_id=d.owner_id,
                status=d.status,
                acl_version=d.acl_version,
                created_at=d.created_at,
                updated_at=d.updated_at,
            )
            for d in documents
        ],
        total=total,
    )


@router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    tenant_id, user_id = _require_tenant_user(current_user)
    service = DocumentService(db)
    document = await service.get_document(document_id, tenant_id, user_id=user_id)
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )

    return DocumentResponse(
        id=document.id,
        tenant_id=document.tenant_id,
        folder_id=document.folder_id,
        title=document.title,
        filename=document.filename,
        mime_type=document.mime_type,
        size_bytes=document.size_bytes,
        sha256=document.sha256,
        sensitivity=document.sensitivity,
        owner_id=document.owner_id,
        status=document.status,
        acl_version=document.acl_version,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


_EXT_TO_MIME = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
}


@router.post("/datasets/upload", status_code=status.HTTP_201_CREATED)
async def upload_dataset_zip(
    zip_file: UploadFile = File(...),
    acl_map_file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Upload and unzip a dataset archive + acl_map.json without starting ingestion yet."""
    tenant_id, owner_id = _require_tenant_admin(current_user)

    raw_acl = await acl_map_file.read()
    try:
        acl_data = json.loads(raw_acl.decode("utf-8"))
        if not isinstance(acl_data, dict):
            raise ValueError("acl_map.json must be a JSON object")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid acl_map.json: {exc}",
        )

    raw_zip = await zip_file.read()
    batch_id = uuid4()
    uploaded_count = 0

    existing_groups = (
        await db.execute(
            select(Group).where(Group.tenant_id == tenant_id, Group.deleted_at.is_(None))
        )
    ).scalars().all()
    group_by_name = {g.name.lower(): g for g in existing_groups}

    existing_folders = (
        await db.execute(
            select(Folder).where(Folder.tenant_id == tenant_id, Folder.deleted_at.is_(None))
        )
    ).scalars().all()
    folder_by_name = {f.name.lower(): f for f in existing_folders}

    try:
        zf = zipfile.ZipFile(BytesIO(raw_zip))
    except zipfile.BadZipFile:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid .zip file")

    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/").lstrip("/")
            if not raw_name or ".." in raw_name.split("/") or raw_name.startswith("__MACOSX"):
                continue

            ext = Path(raw_name).suffix.lower()
            mime_type = _EXT_TO_MIME.get(ext) or mimetypes.guess_type(raw_name)[0]
            if ext not in _EXT_TO_MIME:
                continue

            file_bytes = zf.read(info.filename)
            if not file_bytes:
                continue

            # Match ACL entry by full rel path or path stripped of top-level folder
            parts = raw_name.split("/")
            candidates = [raw_name]
            if len(parts) > 1:
                candidates.append("/".join(parts[1:]))
            acl_entry = None
            for cand in candidates:
                if cand in acl_data:
                    acl_entry = acl_data[cand]
                    break
            sensitivity = (
                int(acl_entry.get("sensitivity", 0))
                if isinstance(acl_entry, dict)
                else int(acl_entry or 0)
            )
            sensitivity = max(0, min(3, sensitivity))

            dept_name = parts[1] if len(parts) > 2 else (parts[0] if len(parts) > 1 else "general")
            dept_key = dept_name.lower()
            folder = folder_by_name.get(dept_key)
            if folder is None:
                folder = Folder(
                    tenant_id=tenant_id,
                    name=dept_name,
                    path=f"/{dept_name}",
                    sensitivity=0,
                    created_by=owner_id,
                )
                db.add(folder)
                await db.flush()
                folder_by_name[dept_key] = folder

            doc_id = uuid4()
            storage_key, saved_size, sha256 = storage_service.save_file(
                tenant_id=tenant_id,
                document_id=doc_id,
                file_obj=BytesIO(file_bytes),
                filename=Path(raw_name).name,
                mime_type=mime_type or "text/plain",
            )

            doc = Document(
                id=doc_id,
                tenant_id=tenant_id,
                folder_id=folder.id,
                title=Path(raw_name).stem,
                filename=Path(raw_name).name,
                mime_type=mime_type or "application/octet-stream",
                size_bytes=saved_size,
                sha256=sha256,
                storage_path=storage_key,
                sensitivity=sensitivity,
                owner_id=owner_id,
                status=DocumentStatus.uploaded.value,
                batch_id=batch_id,
            )
            db.add(doc)
            await db.flush()

            if sensitivity == 0:
                for grp in group_by_name.values():
                    db.add(
                        DocumentACL(
                            document_id=doc.id,
                            tenant_id=tenant_id,
                            principal_type=ACLPrincipalType.group.value,
                            principal_id=grp.id,
                            permission=ACLPermission.allow.value,
                        )
                    )
            else:
                grp = group_by_name.get(dept_key)
                if grp is None:
                    grp = Group(tenant_id=tenant_id, name=dept_name, description=f"{dept_name} department")
                    db.add(grp)
                    await db.flush()
                    group_by_name[dept_key] = grp
                db.add(
                    DocumentACL(
                        document_id=doc.id,
                        tenant_id=tenant_id,
                        principal_type=ACLPrincipalType.group.value,
                        principal_id=grp.id,
                        permission=ACLPermission.allow.value,
                    )
                )

            uploaded_count += 1

    await db.flush()
    return {"batch_id": str(batch_id), "status": "uploaded", "total_files": uploaded_count}


@router.post("/batches/{batch_id}/run", status_code=status.HTTP_202_ACCEPTED)
async def run_ingestion_batch(
    batch_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Enqueue ingestion jobs for all uploaded documents in a batch."""
    tenant_id, _ = _require_tenant_admin(current_user)

    docs = (
        await db.execute(
            select(Document).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
                Document.status.in_([DocumentStatus.uploaded.value, DocumentStatus.failed.value]),
            )
        )
    ).scalars().all()

    if not docs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No uploaded documents found for this batch",
        )

    for doc in docs:
        doc.status = DocumentStatus.pending.value
        job = IngestionJob(
            document_id=doc.id,
            tenant_id=tenant_id,
            status=JobStatus.queued.value,
            idempotency_key=f"batch:{batch_id}:{doc.id}:{uuid4().hex[:8]}",
            payload={
                "storage_path": doc.storage_path,
                "mime_type": doc.mime_type,
                "sensitivity": doc.sensitivity,
                "acl_source": {},
            },
        )
        db.add(job)

    await db.flush()
    return {"batch_id": str(batch_id), "status": "queued"}


@router.get("/batches/{batch_id}/status")
async def get_ingestion_batch_status(
    batch_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return percentage-only embedding/ingestion progress for a batch."""
    tenant_id, _ = _require_tenant_user(current_user)

    docs = (
        await db.execute(
            select(Document).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
            )
        )
    ).scalars().all()

    if not docs:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")

    doc_ids = [d.id for d in docs]
    jobs = (
        await db.execute(
            select(IngestionJob).where(
                IngestionJob.tenant_id == tenant_id,
                IngestionJob.document_id.in_(doc_ids),
            )
        )
    ).scalars().all()
    latest_job_by_doc = {j.document_id: j for j in jobs}

    total_docs = len(docs)
    doc_progress_sum = 0.0
    any_processing = False
    any_failed = False

    for doc in docs:
        if doc.status == DocumentStatus.ready.value:
            doc_progress_sum += 1.0
        elif doc.status == DocumentStatus.failed.value:
            doc_progress_sum += 1.0
            any_failed = True
        elif doc.status in (DocumentStatus.pending.value, DocumentStatus.processing.value):
            any_processing = True
            job = latest_job_by_doc.get(doc.id)
            if job and job.payload:
                tot = job.payload.get("total_chunks") or 0
                emb = job.payload.get("embedded_chunks") or 0
                if tot > 0:
                    doc_progress_sum += min(1.0, emb / tot)

    percent = int(round((doc_progress_sum / max(total_docs, 1)) * 100))
    if all(d.status == DocumentStatus.uploaded.value for d in docs):
        batch_status = "uploaded"
    elif any_processing:
        batch_status = "processing"
    elif any_failed:
        batch_status = "completed_with_errors"
    else:
        batch_status = "completed"
        percent = 100

    return {"batch_id": str(batch_id), "status": batch_status, "percent": percent}


@router.get("/{document_id}/status", response_model=DocumentStatusResponse)
async def get_document_status(
    document_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentStatusResponse:
    tenant_id, user_id = _require_tenant_user(current_user)
    service = DocumentService(db)
    status_data = await service.get_status(document_id, tenant_id, user_id=user_id)
    if not status_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )

    return DocumentStatusResponse(**status_data)


@router.get("/{document_id}/download")
async def download_document(
    document_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    tenant_id, user_id = _require_tenant_user(current_user)
    service = DocumentService(db)
    result = await service.open_download_stream(document_id, tenant_id, user_id=user_id)
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found or file missing",
        )

    stream, filename = result
    safe_filename = filename.replace('"', "").replace("\r", "").replace("\n", "")

    def _iter_stream():
        try:
            while chunk := stream.read(8192):
                yield chunk
        finally:
            stream.close()

    return StreamingResponse(
        _iter_stream(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'},
    )


@router.patch("/{document_id}", response_model=DocumentResponse)
async def update_document(
    document_id: UUID,
    request: DocumentUpdateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    tenant_id, user_id = _require_tenant_admin(current_user)
    service = DocumentService(db)
    document = await service.update_document(
        document_id=document_id,
        tenant_id=tenant_id,
        title=request.title,
        folder_id=request.folder_id,
        sensitivity=request.sensitivity,
        user_id=user_id,
    )
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )

    # Refresh document to ensure all attributes are loaded
    await db.refresh(document)

    return DocumentResponse(
        id=document.id,
        tenant_id=document.tenant_id,
        folder_id=document.folder_id,
        title=document.title,
        filename=document.filename,
        mime_type=document.mime_type,
        size_bytes=document.size_bytes,
        sha256=document.sha256,
        sensitivity=document.sensitivity,
        owner_id=document.owner_id,
        status=document.status,
        acl_version=document.acl_version,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


_EXT_TO_MIME = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
}


@router.post("/datasets/upload", status_code=status.HTTP_201_CREATED)
async def upload_dataset_zip(
    zip_file: UploadFile = File(...),
    acl_map_file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Upload and unzip a dataset archive + acl_map.json without starting ingestion yet."""
    tenant_id, owner_id = _require_tenant_admin(current_user)

    raw_acl = await acl_map_file.read()
    try:
        acl_data = json.loads(raw_acl.decode("utf-8"))
        if not isinstance(acl_data, dict):
            raise ValueError("acl_map.json must be a JSON object")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid acl_map.json: {exc}",
        )

    raw_zip = await zip_file.read()
    batch_id = uuid4()
    uploaded_count = 0

    existing_groups = (
        await db.execute(
            select(Group).where(Group.tenant_id == tenant_id, Group.deleted_at.is_(None))
        )
    ).scalars().all()
    group_by_name = {g.name.lower(): g for g in existing_groups}

    existing_folders = (
        await db.execute(
            select(Folder).where(Folder.tenant_id == tenant_id, Folder.deleted_at.is_(None))
        )
    ).scalars().all()
    folder_by_name = {f.name.lower(): f for f in existing_folders}

    try:
        zf = zipfile.ZipFile(BytesIO(raw_zip))
    except zipfile.BadZipFile:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid .zip file")

    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/").lstrip("/")
            if not raw_name or ".." in raw_name.split("/") or raw_name.startswith("__MACOSX"):
                continue

            ext = Path(raw_name).suffix.lower()
            mime_type = _EXT_TO_MIME.get(ext) or mimetypes.guess_type(raw_name)[0]
            if ext not in _EXT_TO_MIME:
                continue

            file_bytes = zf.read(info.filename)
            if not file_bytes:
                continue

            # Match ACL entry by full rel path or path stripped of top-level folder
            parts = raw_name.split("/")
            candidates = [raw_name]
            if len(parts) > 1:
                candidates.append("/".join(parts[1:]))
            acl_entry = None
            for cand in candidates:
                if cand in acl_data:
                    acl_entry = acl_data[cand]
                    break
            sensitivity = (
                int(acl_entry.get("sensitivity", 0))
                if isinstance(acl_entry, dict)
                else int(acl_entry or 0)
            )
            sensitivity = max(0, min(3, sensitivity))

            dept_name = parts[1] if len(parts) > 2 else (parts[0] if len(parts) > 1 else "general")
            dept_key = dept_name.lower()
            folder = folder_by_name.get(dept_key)
            if folder is None:
                folder = Folder(
                    tenant_id=tenant_id,
                    name=dept_name,
                    path=f"/{dept_name}",
                    sensitivity=0,
                    created_by=owner_id,
                )
                db.add(folder)
                await db.flush()
                folder_by_name[dept_key] = folder

            doc_id = uuid4()
            storage_key, saved_size, sha256 = storage_service.save_file(
                tenant_id=tenant_id,
                document_id=doc_id,
                file_obj=BytesIO(file_bytes),
                filename=Path(raw_name).name,
                mime_type=mime_type or "text/plain",
            )

            doc = Document(
                id=doc_id,
                tenant_id=tenant_id,
                folder_id=folder.id,
                title=Path(raw_name).stem,
                filename=Path(raw_name).name,
                mime_type=mime_type or "application/octet-stream",
                size_bytes=saved_size,
                sha256=sha256,
                storage_path=storage_key,
                sensitivity=sensitivity,
                owner_id=owner_id,
                status=DocumentStatus.uploaded.value,
                batch_id=batch_id,
            )
            db.add(doc)
            await db.flush()

            if sensitivity == 0:
                for grp in group_by_name.values():
                    db.add(
                        DocumentACL(
                            document_id=doc.id,
                            tenant_id=tenant_id,
                            principal_type=ACLPrincipalType.group.value,
                            principal_id=grp.id,
                            permission=ACLPermission.allow.value,
                        )
                    )
            else:
                grp = group_by_name.get(dept_key)
                if grp is None:
                    grp = Group(tenant_id=tenant_id, name=dept_name, description=f"{dept_name} department")
                    db.add(grp)
                    await db.flush()
                    group_by_name[dept_key] = grp
                db.add(
                    DocumentACL(
                        document_id=doc.id,
                        tenant_id=tenant_id,
                        principal_type=ACLPrincipalType.group.value,
                        principal_id=grp.id,
                        permission=ACLPermission.allow.value,
                    )
                )

            uploaded_count += 1

    await db.flush()
    return {"batch_id": str(batch_id), "status": "uploaded", "total_files": uploaded_count}


@router.post("/batches/{batch_id}/run", status_code=status.HTTP_202_ACCEPTED)
async def run_ingestion_batch(
    batch_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Enqueue ingestion jobs for all uploaded documents in a batch."""
    tenant_id, _ = _require_tenant_admin(current_user)

    docs = (
        await db.execute(
            select(Document).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
                Document.status.in_([DocumentStatus.uploaded.value, DocumentStatus.failed.value]),
            )
        )
    ).scalars().all()

    if not docs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No uploaded documents found for this batch",
        )

    for doc in docs:
        doc.status = DocumentStatus.pending.value
        job = IngestionJob(
            document_id=doc.id,
            tenant_id=tenant_id,
            status=JobStatus.queued.value,
            idempotency_key=f"batch:{batch_id}:{doc.id}:{uuid4().hex[:8]}",
            payload={
                "storage_path": doc.storage_path,
                "mime_type": doc.mime_type,
                "sensitivity": doc.sensitivity,
                "acl_source": {},
            },
        )
        db.add(job)

    await db.flush()
    return {"batch_id": str(batch_id), "status": "queued"}


@router.get("/batches/{batch_id}/status")
async def get_ingestion_batch_status(
    batch_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return percentage-only embedding/ingestion progress for a batch."""
    tenant_id, _ = _require_tenant_user(current_user)

    docs = (
        await db.execute(
            select(Document).where(
                Document.tenant_id == tenant_id,
                Document.batch_id == batch_id,
                Document.deleted_at.is_(None),
            )
        )
    ).scalars().all()

    if not docs:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")

    doc_ids = [d.id for d in docs]
    jobs = (
        await db.execute(
            select(IngestionJob).where(
                IngestionJob.tenant_id == tenant_id,
                IngestionJob.document_id.in_(doc_ids),
            )
        )
    ).scalars().all()
    latest_job_by_doc = {j.document_id: j for j in jobs}

    total_docs = len(docs)
    doc_progress_sum = 0.0
    any_processing = False
    any_failed = False

    for doc in docs:
        if doc.status == DocumentStatus.ready.value:
            doc_progress_sum += 1.0
        elif doc.status == DocumentStatus.failed.value:
            doc_progress_sum += 1.0
            any_failed = True
        elif doc.status in (DocumentStatus.pending.value, DocumentStatus.processing.value):
            any_processing = True
            job = latest_job_by_doc.get(doc.id)
            if job and job.payload:
                tot = job.payload.get("total_chunks") or 0
                emb = job.payload.get("embedded_chunks") or 0
                if tot > 0:
                    doc_progress_sum += min(1.0, emb / tot)

    percent = int(round((doc_progress_sum / max(total_docs, 1)) * 100))
    if all(d.status == DocumentStatus.uploaded.value for d in docs):
        batch_status = "uploaded"
    elif any_processing:
        batch_status = "processing"
    elif any_failed:
        batch_status = "completed_with_errors"
    else:
        batch_status = "completed"
        percent = 100

    return {"batch_id": str(batch_id), "status": batch_status, "percent": percent}


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    tenant_id, user_id = _require_tenant_admin(current_user)
    service = DocumentService(db)
    deleted = await service.delete_document(document_id, tenant_id, user_id=user_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )


@router.post("/{document_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
async def reprocess_document(
    document_id: UUID,
    request: DocumentReprocessRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    tenant_id, user_id = _require_tenant_admin(current_user)
    service = DocumentService(db)
    job = await service.reprocess_document(document_id, tenant_id, user_id=user_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )

    return {"job_id": str(job.id), "status": job.status}