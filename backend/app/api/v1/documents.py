from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SYSTEM_TENANT_ID, get_current_user, get_db
from app.schemas.document import (
    DocumentListResponse,
    DocumentReprocessRequest,
    DocumentResponse,
    DocumentStatusResponse,
    DocumentUpdateRequest,
)
from app.services.document import DocumentService
from app.services.storage import StorageError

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