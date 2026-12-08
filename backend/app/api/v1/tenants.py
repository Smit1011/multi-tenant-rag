from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.schemas.tenant_membership import (
    TenantMemberListResponse,
    TenantMemberResponse,
    TenantMemberUpdateRequest,
)

router = APIRouter(prefix="/tenants", tags=["tenant-membership"])


@router.get("/current", response_model=dict)
async def get_current_tenant(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get current tenant information."""
    from app.repositories.user import TenantRepository

    tenant_repo = TenantRepository(db)
    tenant = await tenant_repo.get_by_id(UUID(current_user["tenant_id"]))
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    return {
        "id": str(tenant.id),
        "name": tenant.name,
        "slug": tenant.slug,
        "status": tenant.status.value if hasattr(tenant.status, "value") else str(tenant.status),
        "created_at": tenant.created_at.isoformat(),
    }


@router.get("/current/members", response_model=TenantMemberListResponse)
async def list_members(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TenantMemberListResponse:
    """List members of the current tenant (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can list members",
        )

    tenant_id = UUID(current_user["tenant_id"])

    stmt = (
        select(TenantMember, User)
        .join(User, TenantMember.user_id == User.id)
        .where(
            TenantMember.tenant_id == tenant_id,
            TenantMember.deleted_at.is_(None),
        )
        .offset(skip)
        .limit(limit)
    )

    count_stmt = select(func.count()).select_from(TenantMember).where(
        TenantMember.tenant_id == tenant_id,
        TenantMember.deleted_at.is_(None),
    )

    result = await db.execute(stmt)
    members = result.all()

    from app.models.group import Group, GroupMember
    dept_stmt = (
        select(GroupMember.user_id, Group.name)
        .join(Group, GroupMember.group_id == Group.id)
        .where(
            GroupMember.tenant_id == tenant_id,
            Group.deleted_at.is_(None),
        )
        .order_by(Group.name.asc())
    )
    dept_rows = (await db.execute(dept_stmt)).all()
    dept_by_user: dict[UUID, str] = {}
    for uid, gname in dept_rows:
        dept_by_user[uid] = f"{dept_by_user[uid]}, {gname}" if uid in dept_by_user else gname

    count_result = await db.execute(count_stmt)
    total = count_result.scalar_one()

    return TenantMemberListResponse(
        members=[
            TenantMemberResponse(
                id=member.id,
                tenant_id=member.tenant_id,
                user_id=member.user_id,
                email=user.email,
                full_name=user.full_name,
                department=dept_by_user.get(member.user_id),
                role=member.role.value if hasattr(member.role, 'value') else member.role,
                clearance=member.clearance,
                status=member.status.value if hasattr(member.status, 'value') else member.status,
                joined_at=member.joined_at,
                deleted_at=member.deleted_at,
            )
            for member, user in members
        ],
        total=total,
    )


@router.get("/current/members/{user_id}", response_model=TenantMemberResponse)
async def get_member(
    user_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TenantMemberResponse:
    """Get member details (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can view member details",
        )

    tenant_id = UUID(current_user["tenant_id"])

    from app.repositories.user import TenantMemberRepository
    member_repo = TenantMemberRepository(db)
    member = await member_repo.get_by_user_tenant(user_id, tenant_id)

    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found",
        )

    return TenantMemberResponse(
        id=member.id,
        tenant_id=member.tenant_id,
        user_id=member.user_id,
        role=member.role.value if hasattr(member.role, 'value') else member.role,
        clearance=member.clearance,
        status=member.status.value if hasattr(member.status, 'value') else member.status,
        joined_at=member.joined_at,
        deleted_at=member.deleted_at,
    )


@router.patch("/current/members/{user_id}", response_model=TenantMemberResponse)
async def update_member(
    user_id: UUID,
    request: TenantMemberUpdateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TenantMemberResponse:
    """Update member role, clearance, or status (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can update members",
        )

    tenant_id = UUID(current_user["tenant_id"])

    from app.repositories.user import TenantMemberRepository
    member_repo = TenantMemberRepository(db)
    member = await member_repo.get_by_user_tenant(user_id, tenant_id)

    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found",
        )

    # Prevent self-demotion of last owner
    if request.role is not None and member.role == MemberRole.owner:
        if request.role != "owner":
            # Check if this is the last owner
            stmt = select(TenantMember).where(
                TenantMember.tenant_id == tenant_id,
                TenantMember.role == MemberRole.owner,
                TenantMember.deleted_at.is_(None),
            )
            result = await db.execute(stmt)
            owners = result.scalars().all()
            if len(owners) <= 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot demote the last owner",
                )

    if request.role is not None:
        member.role = MemberRole(request.role)
    if request.clearance is not None:
        member.clearance = request.clearance
    if request.status is not None:
        member.status = MemberStatus(request.status)

    await db.flush()
    await db.refresh(member)

    return TenantMemberResponse(
        id=member.id,
        tenant_id=member.tenant_id,
        user_id=member.user_id,
        role=member.role.value if hasattr(member.role, 'value') else member.role,
        clearance=member.clearance,
        status=member.status.value if hasattr(member.status, 'value') else member.status,
        joined_at=member.joined_at,
        deleted_at=member.deleted_at,
    )


@router.delete("/current/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    user_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Remove a member from the tenant (admin only)."""
    if current_user["roles"][0] not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners and admins can remove members",
        )

    tenant_id = UUID(current_user["tenant_id"])

    from app.repositories.user import TenantMemberRepository
    member_repo = TenantMemberRepository(db)
    member = await member_repo.get_by_user_tenant(user_id, tenant_id)

    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found",
        )

    # Prevent removing last owner
    if member.role == MemberRole.owner:
        stmt = select(TenantMember).where(
            TenantMember.tenant_id == tenant_id,
            TenantMember.role == MemberRole.owner,
            TenantMember.deleted_at.is_(None),
        )
        result = await db.execute(stmt)
        owners = result.scalars().all()
        if len(owners) <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove the last owner",
            )

    await member_repo.delete(member)