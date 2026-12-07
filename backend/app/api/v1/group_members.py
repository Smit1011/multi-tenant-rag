from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.models.group import Group, GroupMember
from app.models.tenant import TenantMember, MemberRole
from app.models.user import User
from app.schemas.group import (
    GroupMemberCreateRequest,
    GroupMemberResponse,
    GroupMemberListResponse,
)

router = APIRouter(prefix="/groups", tags=["group-members"])


@router.post("/{group_id}/members", response_model=GroupMemberResponse, status_code=status.HTTP_201_CREATED)
async def add_group_member(
    group_id: UUID,
    request: GroupMemberCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> GroupMemberResponse:
    """Add a member to a group (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can add group members",
        )

    tenant_id = UUID(current_user["tenant_id"])

    # Verify group exists and belongs to tenant
    group = await db.get(Group, group_id)
    if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    # Verify user exists and is in the same tenant
    user = await db.get(User, request.user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    member = await db.execute(
        select(TenantMember).where(
            TenantMember.user_id == request.user_id,
            TenantMember.tenant_id == tenant_id,
            TenantMember.deleted_at.is_(None),
        )
    )
    if not member.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User is not a member of this tenant",
        )

    # Enforce one active department per user within a tenant
    existing = await db.execute(
        select(GroupMember, Group)
        .join(Group, GroupMember.group_id == Group.id)
        .where(
            GroupMember.tenant_id == tenant_id,
            GroupMember.user_id == request.user_id,
            Group.deleted_at.is_(None),
        )
    )
    existing_row = existing.first()
    if existing_row:
        existing_gm, existing_group = existing_row
        if existing_gm.group_id == group_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="User is already a member of this department",
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"User already belongs to department '{existing_group.name}'. "
                "Remove them from it first before assigning another."
            ),
        )

    group_member = GroupMember(
        group_id=group_id,
        user_id=request.user_id,
        tenant_id=tenant_id,
    )
    db.add(group_member)
    await db.flush()

    return GroupMemberResponse(
        id=group_member.id,
        group_id=group_member.group_id,
        user_id=group_member.user_id,
        tenant_id=group_member.tenant_id,
        created_at=group_member.created_at,
    )


@router.get("/{group_id}/members", response_model=GroupMemberListResponse)
async def list_group_members(
    group_id: UUID,
    skip: int = 0,
    limit: int = 50,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List members of a group (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can list group members",
        )

    tenant_id = UUID(current_user["tenant_id"])
    group = await db.get(Group, group_id)

    if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    stmt = (
        select(GroupMember, User)
        .join(User, GroupMember.user_id == User.id)
        .where(GroupMember.group_id == group_id)
        .offset(skip)
        .limit(limit)
    )

    count_stmt = select(func.count()).select_from(GroupMember).where(
        GroupMember.group_id == group_id,
    )

    result = await db.execute(stmt)
    members = result.all()

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    return GroupMemberListResponse(
        members=[
            GroupMemberResponse(
                id=m.id,
                group_id=m.group_id,
                user_id=m.user_id,
                tenant_id=m.tenant_id,
                full_name=user.full_name,
                email=user.email,
                created_at=m.created_at,
            )
            for m, user in members
        ],
        total=total,
    )


@router.delete("/{group_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_group_member(
    group_id: UUID,
    user_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Remove a member from a group (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can remove group members",
        )

    tenant_id = UUID(current_user["tenant_id"])
    group = await db.get(Group, group_id)

    if not group or group.tenant_id != tenant_id or group.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    stmt = select(GroupMember).where(
        GroupMember.group_id == group_id,
        GroupMember.user_id == user_id,
    )
    result = await db.execute(stmt)
    member = result.scalar_one_or_none()

    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group member not found",
        )

    await db.delete(member)
    await db.flush()