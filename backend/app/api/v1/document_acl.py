from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.models.document import Document, DocumentACL, ACLPrincipalType, ACLPermission
from app.models.tenant import TenantMember, MemberRole
from app.schemas.document_acl import (
    DocumentACLCreateRequest,
    DocumentACLUpdateRequest,
    DocumentACLResponse,
    DocumentACLListResponse,
)

router = APIRouter(prefix="/documents", tags=["document-acl"])


@router.get("/{document_id}/acl", response_model=DocumentACLListResponse)
async def list_document_acl(
    document_id: UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentACLListResponse:
    """List ACL entries for a document (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can view document ACL",
        )

    tenant_id = UUID(current_user["tenant_id"])

    # Verify document exists and belongs to tenant
    from app.models.document import Document
    doc = await db.get(Document, document_id)
    if not doc or doc.tenant_id != UUID(current_user["tenant_id"]) or doc.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )

    stmt = select(DocumentACL).where(
        DocumentACL.document_id == document_id,
        DocumentACL.tenant_id == tenant_id,
    ).offset(skip).limit(limit)

    count_stmt = select(func.count()).select_from(DocumentACL).where(
        DocumentACL.document_id == document_id,
        DocumentACL.tenant_id == tenant_id,
    )

    result = await db.execute(stmt)
    acl_entries = result.scalars().all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    return DocumentACLListResponse(
        acl_entries=[
            DocumentACLResponse(
                id=acl.id,
                document_id=acl.document_id,
                tenant_id=acl.tenant_id,
                principal_type=acl.principal_type.value if hasattr(acl.principal_type, 'value') else acl.principal_type,
                principal_id=acl.principal_id,
                permission=acl.permission.value if hasattr(acl.permission, 'value') else acl.permission,
                created_at=acl.created_at,
            )
            for acl in acl_entries
        ],
        total=total,
    )


@router.put("/{document_id}/acl", response_model=DocumentACLResponse)
async def upsert_document_acl(
    document_id: UUID,
    request: DocumentACLCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentACLResponse:
    """Create or update an ACL entry for a document (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can manage document ACL",
        )

    tenant_id = UUID(current_user["tenant_id"])

    # Verify document exists and belongs to tenant
    from app.models.document import Document
    doc = await db.get(Document, document_id)
    if not doc or doc.tenant_id != UUID(current_user["tenant_id"]) or doc.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found",
        )

    # Verify principal exists and belongs to same tenant
    if request.principal_type == "user":
        from app.models.user import User
        user = await db.get(User, request.principal_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found",
            )
        # Check user is in tenant
        from app.models.tenant import TenantMember
        member = await db.execute(
            select(TenantMember).where(
                TenantMember.user_id == request.principal_id,
                TenantMember.tenant_id == tenant_id,
                TenantMember.deleted_at.is_(None),
            )
        )
        if not member.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User is not a member of this tenant",
            )
    elif request.principal_type == "group":
        from app.models.group import Group
        group = await db.get(Group, request.principal_id)
        if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Group not found",
            )
    elif request.principal_type == "role":
        # Role is just a string, validate it's a valid role
        if request.principal_id not in ["owner", "admin", "member"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid role",
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid principal type",
        )

    # Check if ACL entry already exists
    from app.models.document import DocumentACL, ACLPrincipalType, ACLPermission
    stmt = select(DocumentACL).where(
        DocumentACL.document_id == document_id,
        DocumentACL.tenant_id == tenant_id,
        DocumentACL.principal_type == ACLPrincipalType(request.principal_type),
        DocumentACL.principal_id == request.principal_id,
    )
    result = await db.execute(stmt)
    acl = result.scalar_one_or_none()

    if acl:
        # Update existing
        acl.permission = ACLPermission(request.permission)
        await db.flush()
        await db.refresh(acl)
    else:
        # Create new
        acl = DocumentACL(
            document_id=document_id,
            tenant_id=tenant_id,
            principal_type=ACLPrincipalType(request.principal_type),
            principal_id=request.principal_id,
            permission=ACLPermission(request.permission),
        )
        db.add(acl)
        await db.flush()
        await db.refresh(acl)

    return DocumentACLResponse(
        id=acl.id,
        document_id=acl.document_id,
        tenant_id=acl.tenant_id,
        principal_type=acl.principal_type.value if hasattr(acl.principal_type, 'value') else acl.principal_type,
        principal_id=acl.principal_id,
        permission=acl.permission.value if hasattr(acl.permission, 'value') else acl.permission,
        created_at=acl.created_at,
    )


@router.delete("/{document_id}/acl/{principal_type}/{principal_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document_acl(
    document_id: UUID,
    principal_type: str,
    principal_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete an ACL entry for a document (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can delete document ACL",
        )

    tenant_id = UUID(current_user["tenant_id"])

    from app.models.document import DocumentACL, ACLPrincipalType
    stmt = select(DocumentACL).where(
        DocumentACL.document_id == document_id,
        DocumentACL.tenant_id == tenant_id,
        DocumentACL.principal_type == ACLPrincipalType(principal_type),
        DocumentACL.principal_id == principal_id,
    )
    result = await db.execute(stmt)
    acl = result.scalar_one_or_none()

    if not acl:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="ACL entry not found",
        )

    await db.delete(acl)
    await db.flush()