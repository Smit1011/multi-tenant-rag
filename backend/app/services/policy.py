from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentACL, ACLPrincipalType, ACLPermission
from app.models.folder import Folder
from app.models.chunk import Chunk
from app.models.group import Group, GroupMember
from app.models.tenant import TenantMember, MemberStatus
from app.services.identity import IdentityContext


class SensitivityLevel(int, Enum):
    public = 0
    internal = 1
    confidential = 2
    restricted = 3


@dataclass(slots=True)
class PolicyResult:
    allowed: bool
    reason: str
    rule: str
    sensitivity_ok: bool
    tenant_ok: bool
    applicable_rule: Optional[str] = None


class PolicyEvaluator:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def evaluate_document_access(
        self,
        identity: IdentityContext,
        document: Document,
        folder: Optional[Folder] = None,
    ) -> PolicyResult:
        if document.tenant_id != identity.tenant_id:
            return PolicyResult(
                allowed=False,
                reason="Document belongs to a different tenant",
                rule="tenant_isolation",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="tenant_mismatch",
            )

        if folder and folder.tenant_id != identity.tenant_id:
            return PolicyResult(
                allowed=False,
                reason="Folder belongs to a different tenant",
                rule="tenant_isolation",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="tenant_mismatch",
            )

        if identity.membership_status != "active":
            return PolicyResult(
                allowed=False,
                reason="User membership is not active",
                rule="membership_check",
                sensitivity_ok=False,
                tenant_ok=True,
                applicable_rule="membership_inactive",
            )

        effective_sensitivity = document.sensitivity
        if folder and folder.sensitivity > effective_sensitivity:
            effective_sensitivity = folder.sensitivity

        if identity.clearance < effective_sensitivity:
            return PolicyResult(
                allowed=False,
                reason=f"Insufficient clearance: required {effective_sensitivity}, have {identity.clearance}",
                rule="sensitivity_check",
                sensitivity_ok=False,
                tenant_ok=True,
                applicable_rule="clearance_insufficient",
            )

        if identity.roles and "owner" in identity.roles:
            return PolicyResult(
                allowed=True,
                reason="Owner role grants access",
                rule="role_owner",
                sensitivity_ok=True,
                tenant_ok=True,
                applicable_rule="role_owner_allow",
            )

        acl_result = await self._evaluate_acl(identity, document.id, effective_sensitivity)
        if acl_result is not None:
            return acl_result

        return PolicyResult(
            allowed=False,
            reason="No applicable allow rule found (default deny)",
            rule="default_deny",
            sensitivity_ok=True,
            tenant_ok=True,
            applicable_rule="default_deny",
        )

    async def evaluate_chunk_access(
        self,
        identity: IdentityContext,
        chunk: Chunk,
    ) -> PolicyResult:
        if chunk.tenant_id != identity.tenant_id:
            return PolicyResult(
                allowed=False,
                reason="Chunk belongs to a different tenant",
                rule="tenant_isolation",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="tenant_mismatch",
            )

        if identity.clearance < chunk.sensitivity:
            return PolicyResult(
                allowed=False,
                reason=f"Insufficient clearance for chunk: required {chunk.sensitivity}, have {identity.clearance}",
                rule="sensitivity_check",
                sensitivity_ok=False,
                tenant_ok=True,
                applicable_rule="clearance_insufficient",
            )

        if chunk.denied_users and identity.user_id in chunk.denied_users:
            return PolicyResult(
                allowed=False,
                reason="Explicit user deny on chunk",
                rule="explicit_deny",
                sensitivity_ok=True,
                tenant_ok=True,
                applicable_rule="chunk_user_deny",
            )

        if chunk.allowed_users and identity.user_id in chunk.allowed_users:
            return PolicyResult(
                allowed=True,
                reason="Explicit user allow on chunk",
                rule="explicit_allow",
                sensitivity_ok=True,
                tenant_ok=True,
                applicable_rule="chunk_user_allow",
            )

        if identity.groups and chunk.allowed_groups:
            user_groups = await self._get_user_group_ids(identity.user_id, identity.tenant_id)
            if any(g in chunk.allowed_groups for g in user_groups):
                return PolicyResult(
                    allowed=True,
                    reason="Group allow on chunk",
                    rule="group_allow",
                    sensitivity_ok=True,
                    tenant_ok=True,
                    applicable_rule="chunk_group_allow",
                )

        if identity.roles and chunk.allowed_roles:
            if any(r in chunk.allowed_roles for r in identity.roles):
                return PolicyResult(
                    allowed=True,
                    reason="Role allow on chunk",
                    rule="role_allow",
                    sensitivity_ok=True,
                    tenant_ok=True,
                    applicable_rule="chunk_role_allow",
                )

        return PolicyResult(
            allowed=False,
            reason="No applicable allow rule on chunk (default deny)",
            rule="default_deny",
            sensitivity_ok=True,
            tenant_ok=True,
            applicable_rule="default_deny",
        )

    async def _evaluate_acl(
        self,
        identity: IdentityContext,
        document_id: UUID,
        effective_sensitivity: int,
    ) -> Optional[PolicyResult]:
        stmt = select(DocumentACL).where(
            DocumentACL.document_id == document_id,
            DocumentACL.tenant_id == identity.tenant_id,
        )
        result = await self.db.execute(stmt)
        acl_entries = list(result.scalars().all())

        for acl in acl_entries:
            if acl.permission == ACLPermission.deny:
                if await self._principal_matches(identity, acl):
                    return PolicyResult(
                        allowed=False,
                        reason=f"Explicit deny for {acl.principal_type}",
                        rule="explicit_deny",
                        sensitivity_ok=True,
                        tenant_ok=True,
                        applicable_rule=f"{acl.principal_type}_deny",
                    )

        for acl in acl_entries:
            if acl.permission == ACLPermission.allow:
                if await self._principal_matches(identity, acl):
                    return PolicyResult(
                        allowed=True,
                        reason=f"Allow for {acl.principal_type}",
                        rule="explicit_allow",
                        sensitivity_ok=True,
                        tenant_ok=True,
                        applicable_rule=f"{acl.principal_type}_allow",
                    )

        return None

    async def _principal_matches(
        self,
        identity: IdentityContext,
        acl: DocumentACL,
    ) -> bool:
        if acl.principal_type == ACLPrincipalType.user:
            return acl.principal_id == identity.user_id

        if acl.principal_type == ACLPrincipalType.role:
            return acl.principal_id in [UUID(r) if isinstance(r, str) and len(r) == 36 else r for r in identity.roles if isinstance(r, str) and len(r) == 36]

        if acl.principal_type == ACLPrincipalType.group:
            user_groups = await self._get_user_group_ids(identity.user_id, identity.tenant_id)
            return acl.principal_id in user_groups

        return False

    async def _get_user_group_ids(self, user_id: UUID, tenant_id: UUID) -> list[UUID]:
        stmt = select(GroupMember.group_id).where(
            GroupMember.user_id == user_id,
            GroupMember.tenant_id == tenant_id,
        )
        result = await self.db.execute(stmt)
        return [row[0] for row in result.all()]

    async def get_effective_folder_sensitivity(self, folder_id: UUID) -> int:
        folder = await self.db.get(Folder, folder_id)
        if not folder:
            return SensitivityLevel.public.value

        max_sensitivity = folder.sensitivity
        current = folder
        while current.parent_id:
            parent = await self.db.get(Folder, current.parent_id)
            if not parent or parent.tenant_id != folder.tenant_id:
                break
            if parent.sensitivity > max_sensitivity:
                max_sensitivity = parent.sensitivity
            current = parent

        return max_sensitivity


async def evaluate_document_access(
    db: AsyncSession,
    identity: IdentityContext,
    document: Document,
    folder: Optional[Folder] = None,
) -> PolicyResult:
    evaluator = PolicyEvaluator(db)
    return await evaluator.evaluate_document_access(identity, document, folder)


async def evaluate_chunk_access(
    db: AsyncSession,
    identity: IdentityContext,
    chunk: Chunk,
) -> PolicyResult:
    evaluator = PolicyEvaluator(db)
    return await evaluator.evaluate_chunk_access(identity, chunk)