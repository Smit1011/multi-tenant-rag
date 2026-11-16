from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.models.group import Group, GroupMember
from app.models.tenant import TenantMember, MemberRole
from app.models.user import User
from app.schemas.group import (
    GroupCreateRequest,
    GroupUpdateRequest,
    GroupResponse,
    GroupListResponse,
    GroupMemberCreateRequest,
    GroupMemberResponse,
    GroupMemberListResponse,
)

router = APIRouter(prefix="/groups", tags=["groups"])


@router.post("", response_model=GroupResponse, status_code=status.HTTP_201_CREATED)
async def create_group(
    request: GroupCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GroupResponse:
    """Create a new group (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can create groups",
        )

    tenant_id = UUID(current_user["tenant_id"])

    group = Group(
        tenant_id=tenant_id,
        name=request.name,
        description=request.description,
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)

    return GroupResponse(
        id=group.id,
        tenant_id=group.tenant_id,
        name=group.name,
        description=group.description,
        created_at=group.created_at,
        updated_at=group.updated_at,
    )


@router.get("", response_model=GroupListResponse)
async def list_groups(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GroupListResponse:
    """List groups in the current tenant (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can list groups",
        )

    tenant_id = UUID(current_user["tenant_id"])

    stmt = select(Group).where(
        Group.tenant_id == tenant_id,
        Group.deleted_at.is_(None),
    ).offset(skip).limit(limit)

    count_stmt = select(func.count()).select_from(Group).where(
        Group.tenant_id == tenant_id,
        Group.deleted_at.is_(None),
    )

    result = await db.execute(stmt)
    groups = result.scalars().all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    return GroupListResponse(
        groups=[
            GroupResponse(
                id=g.id,
                tenant_id=g.tenant_id,
                name=g.name,
                description=g.description,
                created_at=g.created_at,
                updated_at=g.updated_at,
            )
            for g in groups
        ],
        total=total,
    )


@router.get("/{group_id}", response_model=GroupResponse)
async def get_group(
    group_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GroupResponse:
    """Get group details (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can view groups",
        )

    tenant_id = UUID(current_user["tenant_id"])
    group = await db.get(Group, group_id)

    if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    return GroupResponse(
        id=group.id,
        tenant_id=group.tenant_id,
        name=group.name,
        description=group.description,
        created_at=group.created_at,
        updated_at=group.updated_at,
    )


@router.patch("/{group_id}", response_model=GroupResponse)
async def update_group(
    group_id: UUID,
    request: GroupUpdateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GroupResponse:
    """Update group (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can update groups",
        )

    tenant_id = UUID(current_user["tenant_id"])
    group = await db.get(Group, group_id)

    if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    if request.name is not None:
        group.name = request.name
    if request.description is not None:
        group.description = request.description

    await db.flush()
    await db.refresh(group)

    return GroupResponse(
        id=group.id,
        tenant_id=group.tenant_id,
        name=group.name,
        description=group.description,
        created_at=group.created_at,
        updated_at=group.updated_at,
    )


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_group(
    group_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete a group (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can delete groups",
        )

    tenant_id = UUID(current_user["tenant_id"])
    group = await db.get(Group, group_id)

    if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    from datetime import datetime, timezone
    group.deleted_at = datetime.now(timezone.utc)
    await db.flush()