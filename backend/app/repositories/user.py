from __future__ import annotations

from typing import Optional
from uuid import UUID
import uuid

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User, RefreshToken, PasswordResetToken
from app.models.tenant import Tenant, TenantMember
from app.models.invite import Invite, InviteStatus, InviteType


class UserRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, user_id: UUID) -> Optional[User]:
        return await self.db.get(User, user_id)

    async def get_by_email(self, email: str) -> Optional[User]:
        stmt = select(User).where(User.email == email, User.deleted_at.is_(None))
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        email: str,
        password_hash: str,
        full_name: Optional[str] = None,
    ) -> User:
        user = User(email=email, password_hash=password_hash, full_name=full_name)
        self.db.add(user)
        await self.db.flush()
        return user

    async def update(self, user: User) -> User:
        await self.db.flush()
        return user

    async def get_by_tenant(
        self,
        user_id: UUID,
        tenant_id: UUID,
    ) -> Optional[User]:
        stmt = (
            select(User)
            .join(TenantMember, TenantMember.user_id == User.id)
            .where(
                User.id == user_id,
                TenantMember.tenant_id == tenant_id,
                TenantMember.deleted_at.is_(None),
            )
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()


class RefreshTokenRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self,
        user_id: UUID,
        tenant_id: UUID,
        token_hash: str,
        family_id: UUID,
        expires_at,
    ) -> RefreshToken:
        token = RefreshToken(
            user_id=user_id,
            tenant_id=tenant_id,
            token_hash=token_hash,
            family_id=family_id,
            expires_at=expires_at,
        )
        self.db.add(token)
        await self.db.flush()
        return token

    async def get_by_hash(self, token_hash: str, for_update: bool = False) -> Optional[RefreshToken]:
        stmt = select(RefreshToken).where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked_at.is_(None),
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_hash_any_status(self, token_hash: str, for_update: bool = False) -> Optional[RefreshToken]:
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def revoke_family(self, family_id: UUID) -> int:
        stmt = (
            select(RefreshToken)
            .where(
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .with_for_update()
        )
        result = await self.db.execute(stmt)
        tokens = result.scalars().all()
        for token in tokens:
            token.revoked_at = func.now()
        await self.db.flush()
        return len(tokens)

    async def revoke_user_tokens(self, user_id: UUID) -> int:
        from app.db.session import platform_session_factory
        from app.services.identity import get_user_tenants
        from app.db.session import set_tenant_context

        # If platform session factory is available, use it to revoke across all tenants without RLS block
        if platform_session_factory is not None:
            async with platform_session_factory() as session:
                stmt = (
                    select(RefreshToken)
                    .where(
                        RefreshToken.user_id == user_id,
                        RefreshToken.revoked_at.is_(None),
                    )
                    .with_for_update()
                )
                result = await session.execute(stmt)
                tokens = result.scalars().all()
                for token in tokens:
                    token.revoked_at = func.now()
                await session.commit()
                return len(tokens)

        # Fallback for standard session: iterate user's tenants and revoke within each tenant context
        memberships = await get_user_tenants(self.db, user_id)
        tenant_ids = {UUID(m["tenant_id"]) for m in memberships}
        # Also include system tenant in case user has system sessions
        from app.api.v1.auth import SYSTEM_TENANT_ID
        tenant_ids.add(SYSTEM_TENANT_ID)

        total_revoked = 0
        for t_id in tenant_ids:
            try:
                await set_tenant_context(self.db, t_id)
                stmt = (
                    select(RefreshToken)
                    .where(
                        RefreshToken.user_id == user_id,
                        RefreshToken.revoked_at.is_(None),
                    )
                    .with_for_update()
                )
                result = await self.db.execute(stmt)
                tokens = result.scalars().all()
                for token in tokens:
                    token.revoked_at = func.now()
                total_revoked += len(tokens)
            except Exception:
                pass

        await self.db.flush()
        return total_revoked

    async def get_revoked_by_family(self, family_id: UUID) -> Optional[RefreshToken]:
        stmt = (
            select(RefreshToken)
            .where(RefreshToken.family_id == family_id)
            .order_by(RefreshToken.created_at.desc())
        )
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def revoke_token(self, token: RefreshToken) -> None:
        token.revoked_at = func.now()
        await self.db.flush()


class PasswordResetTokenRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self,
        user_id: UUID,
        token_hash: str,
        expires_at,
    ) -> PasswordResetToken:
        token = PasswordResetToken(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        self.db.add(token)
        await self.db.flush()
        return token

    async def get_by_hash(self, token_hash: str) -> Optional[PasswordResetToken]:
        stmt = select(PasswordResetToken).where(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used_at.is_(None),
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def mark_used(self, token: PasswordResetToken) -> None:
        token.used_at = func.now()
        await self.db.flush()


class TenantRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, tenant_id: UUID) -> Optional[Tenant]:
        return await self.db.get(Tenant, tenant_id)

    async def get_by_slug(self, slug: str) -> Optional[Tenant]:
        stmt = select(Tenant).where(Tenant.slug == slug, Tenant.deleted_at.is_(None))
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def create(self, name: str, slug: str) -> Tenant:
        tenant = Tenant(
            id=uuid.uuid4(),
            name=name,
            slug=slug,
        )
        self.db.add(tenant)
        await self.db.flush()
        return tenant


class TenantMemberRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_user_tenant(
        self,
        user_id: UUID,
        tenant_id: UUID,
    ) -> Optional[TenantMember]:
        stmt = select(TenantMember).where(
            TenantMember.user_id == user_id,
            TenantMember.tenant_id == tenant_id,
            TenantMember.deleted_at.is_(None),
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        user_id: UUID,
        tenant_id: UUID,
        role: str,
        clearance: int = 0,
    ) -> TenantMember:
        member = TenantMember(
            user_id=user_id,
            tenant_id=tenant_id,
            role=role,
            clearance=clearance,
        )
        self.db.add(member)
        await self.db.flush()
        return member

    async def update_role(
        self,
        member: TenantMember,
        role: str,
        clearance: int,
    ) -> TenantMember:
        member.role = role
        member.clearance = clearance
        await self.db.flush()
        return member


class InviteRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, invite_id: UUID) -> Optional[Invite]:
        return await self.db.get(Invite, invite_id)

    async def get_by_token_hash(
        self, token_hash: str, for_update: bool = False
    ) -> Optional[Invite]:
        stmt = select(Invite).where(Invite.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_tenant_slug(self, tenant_slug: str) -> Optional[Invite]:
        stmt = select(Invite).where(
            Invite.tenant_slug == tenant_slug,
            Invite.invite_type == InviteType.tenant_admin,
            Invite.status == InviteStatus.pending.value,
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        tenant_id: UUID,
        token_hash: str,
        expires_at,
        created_by: UUID,
        email: Optional[str] = None,
        role: str = "member",
        group_id: Optional[UUID] = None,
        max_uses: int = 1,
    ) -> Invite:
        invite = Invite(
            tenant_id=tenant_id,
            token_hash=token_hash,
            expires_at=expires_at,
            created_by=created_by,
            email=email,
            role=role,
            group_id=group_id,
            max_uses=max_uses,
        )
        self.db.add(invite)
        await self.db.flush()
        return invite

    async def list_by_tenant(
        self,
        tenant_id: UUID,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[list[Invite], int]:
        stmt = (
            select(Invite)
            .where(Invite.tenant_id == tenant_id)
            .order_by(Invite.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
        count_stmt = select(func.count()).select_from(Invite).where(Invite.tenant_id == tenant_id)

        result = await self.db.execute(stmt)
        invites = result.scalars().all()

        count_result = await self.db.execute(count_stmt)
        total = count_result.scalar_one()

        return list(invites), total

    async def consume_use(self, invite: Invite) -> Invite:
        invite.used_count += 1
        if invite.used_count >= invite.max_uses:
            invite.status = InviteStatus.accepted.value
        await self.db.flush()
        return invite

    async def revoke(self, invite: Invite) -> Invite:
        from datetime import datetime, timezone
        invite.status = InviteStatus.revoked.value
        invite.revoked_at = datetime.now(timezone.utc)
        await self.db.flush()
        return invite