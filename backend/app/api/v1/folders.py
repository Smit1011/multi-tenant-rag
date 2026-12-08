from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.api.v1.documents import _require_tenant_admin, _require_tenant_user
from app.models.folder import Folder
from app.models.tenant import TenantMember, MemberRole
from app.schemas.folder import (
    FolderCreateRequest,
    FolderUpdateRequest,
    FolderResponse,
    FolderListResponse,
)

router = APIRouter(prefix="/folders", tags=["folders"])


@router.post("", response_model=FolderResponse, status_code=status.HTTP_201_CREATED)
async def create_folder(
    request: FolderCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderResponse:
    """Create a new folder (admin only)."""
    tenant_id, user_id = _require_tenant_admin(current_user)

    # Verify parent folder if provided
    if request.parent_id:
        parent = await db.get(Folder, request.parent_id)
        if not parent or parent.tenant_id != UUID(current_user["tenant_id"]) or parent.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent folder not found",
            )

    # Build path
    if request.parent_id:
        parent = await db.get(Folder, request.parent_id)
        path = f"{parent.path}/{request.name}"
    else:
        path = f"/{request.name}"

    # Calculate effective sensitivity (strictest of parent hierarchy and self)
    effective_sensitivity = request.sensitivity
    if request.parent_id:
        from app.services.policy import PolicyEvaluator
        parent_sensitivity = await PolicyEvaluator(db).get_effective_folder_sensitivity(request.parent_id)
        if parent_sensitivity > effective_sensitivity:
            effective_sensitivity = parent_sensitivity

    folder = Folder(
        tenant_id=tenant_id,
        parent_id=request.parent_id,
        name=request.name,
        path=path,
        sensitivity=effective_sensitivity,
        created_by=user_id,
    )
    db.add(folder)
    await db.flush()
    await db.refresh(folder)

    return FolderResponse(
        id=folder.id,
        tenant_id=folder.tenant_id,
        parent_id=folder.parent_id,
        name=folder.name,
        path=folder.path,
        sensitivity=folder.sensitivity,
        created_by=folder.created_by,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
        deleted_at=folder.deleted_at,
    )


@router.get("", response_model=FolderListResponse)
async def list_folders(
    skip: int = 0,
    limit: int = 50,
    parent_id: Optional[UUID] = Query(None),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderListResponse:
    """List folders in the current tenant."""
    tenant_id, _ = _require_tenant_user(current_user)

    stmt = select(Folder).where(
        Folder.tenant_id == tenant_id,
        Folder.deleted_at.is_(None),
    )

    if parent_id is not None:
        stmt = stmt.where(Folder.parent_id == parent_id)
    else:
        stmt = stmt.where(Folder.parent_id.is_(None))

    stmt = stmt.offset(skip).limit(limit)

    count_stmt = select(func.count()).select_from(Folder).where(
        Folder.tenant_id == tenant_id,
        Folder.deleted_at.is_(None),
    )
    if parent_id is not None:
        count_stmt = count_stmt.where(Folder.parent_id == parent_id)
    else:
        count_stmt = count_stmt.where(Folder.parent_id.is_(None))

    result = await db.execute(stmt)
    folders = result.scalars().all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    return FolderListResponse(
        folders=[
            FolderResponse(
                id=f.id,
                tenant_id=f.tenant_id,
                parent_id=f.parent_id,
                name=f.name,
                path=f.path,
                sensitivity=f.sensitivity,
                created_by=f.created_by,
                created_at=f.created_at,
                updated_at=f.updated_at,
                deleted_at=f.deleted_at,
            )
            for f in folders
        ],
        total=total,
    )


@router.get("/{folder_id}", response_model=FolderResponse)
async def get_folder(
    folder_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderResponse:
    """Get folder details."""
    tenant_id, _ = _require_tenant_user(current_user)
    folder = await db.get(Folder, folder_id)

    if not folder or folder.tenant_id != tenant_id or folder.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Folder not found",
        )

    return FolderResponse(
        id=folder.id,
        tenant_id=folder.tenant_id,
        parent_id=folder.parent_id,
        name=folder.name,
        path=folder.path,
        sensitivity=folder.sensitivity,
        created_by=folder.created_by,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
        deleted_at=folder.deleted_at,
    )


@router.patch("/{folder_id}", response_model=FolderResponse)
async def update_folder(
    folder_id: UUID,
    request: FolderUpdateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FolderResponse:
    """Update a folder (admin only)."""
    tenant_id, _ = _require_tenant_admin(current_user)
    folder = await db.get(Folder, folder_id)

    if not folder or folder.tenant_id != tenant_id or folder.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Folder not found",
        )

    if request.name is not None:
        folder.name = request.name
    if request.parent_id is not None:
        # Verify parent exists and is in same tenant
        if request.parent_id:
            parent = await db.get(Folder, request.parent_id)
            if not parent or parent.tenant_id != tenant_id or parent.deleted_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Parent folder not found",
                )
            # Prevent circular references
            if parent.id == folder_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot set folder as its own parent",
                )
        folder.parent_id = request.parent_id

    if request.sensitivity is not None:
        folder.sensitivity = request.sensitivity

    if folder.parent_id:
        from app.services.policy import PolicyEvaluator
        parent_sensitivity = await PolicyEvaluator(db).get_effective_folder_sensitivity(folder.parent_id)
        if parent_sensitivity > folder.sensitivity:
            folder.sensitivity = parent_sensitivity

    await db.flush()
    await db.refresh(folder)

    return FolderResponse(
        id=folder.id,
        tenant_id=folder.tenant_id,
        parent_id=folder.parent_id,
        name=folder.name,
        path=folder.path,
        sensitivity=folder.sensitivity,
        created_by=folder.created_by,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
        deleted_at=folder.deleted_at,
    )


@router.delete("/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_folder(
    folder_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete a folder, its child folders, and all documents inside them (admin only)."""
    tenant_id, actor_id = _require_tenant_admin(current_user)
    folder = await db.get(Folder, folder_id)

    if not folder or folder.tenant_id != tenant_id or folder.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Folder not found",
        )

    from datetime import datetime, timezone

    from app.models.document import Document
    from app.services.document import DocumentService

    # Collect target folder and any active nested subfolders
    sub_stmt = select(Folder).where(
        Folder.tenant_id == tenant_id,
        Folder.deleted_at.is_(None),
        Folder.path.like(f"{folder.path}/%"),
    )
    subfolders = list((await db.execute(sub_stmt)).scalars().all())
    target_folders = [folder, *subfolders]
    target_folder_ids = [f.id for f in target_folders]

    # Soft-delete all active documents inside those folders (and schedule storage cleanup)
    docs_stmt = select(Document).where(
        Document.tenant_id == tenant_id,
        Document.folder_id.in_(target_folder_ids),
        Document.deleted_at.is_(None),
    )
    docs = list((await db.execute(docs_stmt)).scalars().all())
    doc_service = DocumentService(db)
    for doc in docs:
        await doc_service.delete_document(doc.id, tenant_id, user_id=actor_id)

    now = datetime.now(timezone.utc)
    for f in target_folders:
        f.deleted_at = now
    await db.flush()