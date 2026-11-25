from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.group import Group, GroupMember
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus, TenantStatus
from app.models.user import User


@dataclass(slots=True)
class IdentityContext:
    user_id: UUID
    tenant_id: UUID
    tenant_slug: str
    tenant_name: str
    email: str
    full_name: Optional[str]
    roles: list[str]
    groups: list[str]
    clearance: int
    membership_status: str
    acl_version: int
    permission_version: int
    is_active: bool


async def resolve_identity(
    db: AsyncSession,
    user_id: UUID,
    tenant_id: UUID,
) -> IdentityContext | None:
    """Resolve full identity context for a user in a tenant."""
    # Ensure transaction and tenant context are set before tenant-protected queries
    from app.db.session import set_tenant_context
    if not db.in_transaction():
        await db.begin()
    await set_tenant_context(db, tenant_id)

    # Get user
    user = await db.get(User, user_id)
    if not user or not user.is_active or user.deleted_at is not None:
        return None

    # Get tenant membership
    stmt = select(TenantMember).where(
        TenantMember.user_id == user_id,
        TenantMember.tenant_id == tenant_id,
        TenantMember.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    member = result.scalar_one_or_none()
    if not member or member.status != MemberStatus.active or member.deleted_at is not None:
        return None

    # Get tenant
    tenant = await db.get(Tenant, tenant_id)
    if not tenant or (tenant.status != TenantStatus.active and tenant.status != "active") or tenant.deleted_at is not None:
        return None

    # Get groups
    stmt = select(Group.name).join(GroupMember).where(
        GroupMember.user_id == user_id,
        GroupMember.tenant_id == tenant_id,
        Group.deleted_at.is_(None),
    )
    result = await db.execute(stmt)
    groups = [row[0] for row in result.all()]

    # Get permission version from tenant (or use acl_version as proxy)
    permission_version = 1  # Could be a separate counter in future

    # Handle both enum and string cases for role and status
    role_value = member.role.value if hasattr(member.role, 'value') else member.role
    status_value = member.status.value if hasattr(member.status, 'value') else member.status
    
    return IdentityContext(
        user_id=user_id,
        tenant_id=tenant_id,
        tenant_slug=tenant.slug,
        tenant_name=tenant.name,
        email=user.email,
        full_name=user.full_name,
        roles=[role_value],
        groups=groups,
        clearance=member.clearance,
        membership_status=status_value,
        acl_version=1,  # Could be aggregated from documents
        permission_version=permission_version,
        is_active=user.is_active,
    )


async def get_user_tenants(db: AsyncSession, user_id: UUID) -> list[dict]:
    """Get all active tenant memberships for a user.

    Because tenant_members and tenants have FORCE ROW LEVEL SECURITY
    scoped to a single tenant_id, cross-tenant membership queries require
    the platform session (which uses the BYPASSRLS rag_platform role)
    to discover a user's memberships across different tenants.
    """
    from app.db.session import platform_session_factory

    stmt = (
        select(TenantMember, Tenant)
        .join(Tenant, Tenant.id == TenantMember.tenant_id)
        .where(
            TenantMember.user_id == user_id,
            TenantMember.deleted_at.is_(None),
            TenantMember.status == MemberStatus.active,
            Tenant.status == TenantStatus.active,
            Tenant.deleted_at.is_(None),
        )
    )

    if platform_session_factory is not None:
        async with platform_session_factory() as session:
            result = await session.execute(stmt)
            rows = result.all()
    else:
        result = await db.execute(stmt)
        rows = result.all()

    memberships = []
    for member, tenant in rows:
        role_value = member.role.value if hasattr(member.role, "value") else str(member.role)
        status_value = member.status.value if hasattr(member.status, "value") else str(member.status)
        memberships.append(
            {
                "tenant_id": str(member.tenant_id),
                "tenant_name": tenant.name,
                "tenant_slug": tenant.slug,
                "role": role_value,
                "clearance": member.clearance,
                "status": status_value,
                "joined_at": member.joined_at,
            }
        )
    return memberships