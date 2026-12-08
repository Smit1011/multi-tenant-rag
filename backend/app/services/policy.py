from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional
from uuid import NAMESPACE_DNS, UUID, uuid5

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


ROLE_PRINCIPAL_IDS: dict[str, UUID] = {
    role_name: uuid5(NAMESPACE_DNS, f"role:{role_name}")
    for role_name in ("admin", "member", "owner")
}


def role_to_principal_id(role_name: str) -> UUID:
    """Return deterministic UUID for a tenant role name."""
    return ROLE_PRINCIPAL_IDS.get(role_name) or uuid5(NAMESPACE_DNS, f"role:{role_name}")


_UUID_TO_ROLE_NAME: dict[UUID, str] = {v: k for k, v in ROLE_PRINCIPAL_IDS.items()}


async def build_document_acl_metadata(
    db: AsyncSession,
    document: Document,
) -> tuple[int, dict[str, list]]:
    """Compute effective sensitivity and denormalized ACL arrays from live Document, Folder, and DocumentACL."""
    evaluator = PolicyEvaluator(db)
    effective_sensitivity = document.sensitivity or 0
    if getattr(document, "folder_id", None) is not None:
        folder_sens = await evaluator.get_effective_folder_sensitivity(document.folder_id)
        if folder_sens > effective_sensitivity:
            effective_sensitivity = folder_sens

    stmt = select(DocumentACL).where(
        DocumentACL.document_id == document.id,
        DocumentACL.tenant_id == document.tenant_id,
    )
    result = await db.execute(stmt)
    entries = list(result.scalars().all())

    allowed_roles: list[str] = []
    allowed_groups: list[UUID] = []
    allowed_users: list[UUID] = []
    denied_users: list[UUID] = []

    for entry in entries:
        if entry.permission == ACLPermission.deny:
            if entry.principal_type == ACLPrincipalType.user and entry.principal_id not in denied_users:
                denied_users.append(entry.principal_id)
        elif entry.permission == ACLPermission.allow:
            if entry.principal_type == ACLPrincipalType.user and entry.principal_id not in allowed_users:
                allowed_users.append(entry.principal_id)
            elif entry.principal_type == ACLPrincipalType.group and entry.principal_id not in allowed_groups:
                allowed_groups.append(entry.principal_id)
            elif entry.principal_type == ACLPrincipalType.role:
                role_str = _UUID_TO_ROLE_NAME.get(entry.principal_id, str(entry.principal_id))
                if role_str not in allowed_roles:
                    allowed_roles.append(role_str)

    return effective_sensitivity, {
        "allowed_roles": allowed_roles,
        "allowed_groups": allowed_groups,
        "allowed_users": allowed_users,
        "denied_users": denied_users,
    }


# In-memory ACL cache keyed by (tenant_id, document_id) -> list[DocumentACL]
_DOCUMENT_ACL_CACHE: dict[tuple[UUID, UUID], list[DocumentACL]] = {}


def invalidate_document_acl_cache(tenant_id: UUID, document_id: Optional[UUID] = None) -> None:
    """Invalidate cached ACL entries for a document or an entire tenant."""
    if document_id is not None:
        _DOCUMENT_ACL_CACHE.pop((tenant_id, document_id), None)
    else:
        keys_to_remove = [k for k in _DOCUMENT_ACL_CACHE if k[0] == tenant_id]
        for k in keys_to_remove:
            _DOCUMENT_ACL_CACHE.pop(k, None)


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
        identity: Optional[IdentityContext],
        document: Document,
        folder: Optional[Folder] = None,
    ) -> PolicyResult:
        if identity is None:
            return PolicyResult(
                allowed=False,
                reason="Unauthenticated or missing identity (default deny)",
                rule="default_deny",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="default_deny",
            )

        if document.tenant_id != identity.tenant_id:
            return PolicyResult(
                allowed=False,
                reason="Document belongs to a different tenant",
                rule="tenant_isolation",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="tenant_mismatch",
            )

        if folder is None and getattr(document, "folder_id", None) is not None:
            folder = await self.db.get(Folder, document.folder_id)

        if folder and folder.tenant_id != identity.tenant_id:
            return PolicyResult(
                allowed=False,
                reason="Folder belongs to a different tenant",
                rule="tenant_isolation",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="tenant_mismatch",
            )

        if not identity.is_active:
            return PolicyResult(
                allowed=False,
                reason="User account is not active",
                rule="membership_check",
                sensitivity_ok=False,
                tenant_ok=True,
                applicable_rule="user_inactive",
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
        if folder:
            folder_sensitivity = folder.sensitivity
            if getattr(folder, "parent_id", None) is not None:
                ancestor_sensitivity = await self.get_effective_folder_sensitivity(folder.id)
                if ancestor_sensitivity > folder_sensitivity:
                    folder_sensitivity = ancestor_sensitivity
            if folder_sensitivity > effective_sensitivity:
                effective_sensitivity = folder_sensitivity

        user_clearance = identity.clearance if identity.clearance is not None else -1
        if user_clearance < effective_sensitivity:
            return PolicyResult(
                allowed=False,
                reason=f"Insufficient clearance: required {effective_sensitivity}, have {identity.clearance}",
                rule="sensitivity_check",
                sensitivity_ok=False,
                tenant_ok=True,
                applicable_rule="clearance_insufficient",
            )

        # Evaluate explicit ACL rules first so deny-overrides-allow is strictly enforced
        acl_result = await self._evaluate_acl(identity, document.id, effective_sensitivity)
        if acl_result is not None:
            # If an explicit deny matched, it overrides all roles including owner
            if not acl_result.allowed:
                return acl_result
            # If an explicit allow matched, return it
            return acl_result

        # In the absence of an explicit ACL deny, tenant admin/owner role grants default access
        if identity.roles and any(r in ("admin", "owner") for r in identity.roles):
            return PolicyResult(
                allowed=True,
                reason="Admin role grants access",
                rule="role_admin",
                sensitivity_ok=True,
                tenant_ok=True,
                applicable_rule="role_admin_allow",
            )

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
        identity: Optional[IdentityContext],
        chunk: Chunk,
    ) -> PolicyResult:
        if identity is None:
            return PolicyResult(
                allowed=False,
                reason="Unauthenticated or missing identity (default deny)",
                rule="default_deny",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="default_deny",
            )

        if chunk.tenant_id != identity.tenant_id:
            return PolicyResult(
                allowed=False,
                reason="Chunk belongs to a different tenant",
                rule="tenant_isolation",
                sensitivity_ok=False,
                tenant_ok=False,
                applicable_rule="tenant_mismatch",
            )

        if not identity.is_active:
            return PolicyResult(
                allowed=False,
                reason="User account is not active",
                rule="membership_check",
                sensitivity_ok=False,
                tenant_ok=True,
                applicable_rule="user_inactive",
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

        user_clearance = identity.clearance if identity.clearance is not None else -1
        if user_clearance < chunk.sensitivity:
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
            if not identity.roles:
                return False
            matched_role_ids: set[UUID] = set()
            for r in identity.roles:
                if not isinstance(r, str):
                    continue
                if r in ROLE_PRINCIPAL_IDS:
                    matched_role_ids.add(ROLE_PRINCIPAL_IDS[r])
                try:
                    matched_role_ids.add(UUID(r))
                except ValueError:
                    continue
            return acl.principal_id in matched_role_ids

        if acl.principal_type == ACLPrincipalType.group:
            user_groups = await self._get_user_group_ids(identity.user_id, identity.tenant_id)
            return acl.principal_id in user_groups

        return False

    async def _get_user_group_ids(self, user_id: UUID, tenant_id: UUID) -> list[UUID]:
        stmt = (
            select(GroupMember.group_id)
            .join(Group, Group.id == GroupMember.group_id)
            .where(
                GroupMember.user_id == user_id,
                GroupMember.tenant_id == tenant_id,
                Group.tenant_id == tenant_id,
                Group.deleted_at.is_(None),
            )
        )
        result = await self.db.execute(stmt)
        return [row[0] for row in result.all()]

    async def get_effective_folder_sensitivity(self, folder_id: UUID) -> int:
        folder = await self.db.get(Folder, folder_id)
        if not folder:
            return SensitivityLevel.public.value

        max_sensitivity = folder.sensitivity
        current = folder
        visited: set[UUID] = {folder.id}
        while current.parent_id and current.parent_id not in visited:
            visited.add(current.parent_id)
            parent = await self.db.get(Folder, current.parent_id)
            if not parent or parent.tenant_id != folder.tenant_id:
                break
            if parent.sensitivity > max_sensitivity:
                max_sensitivity = parent.sensitivity
            current = parent

        return max_sensitivity


async def evaluate_document_access(
    db: AsyncSession,
    identity: Optional[IdentityContext],
    document: Document,
    folder: Optional[Folder] = None,
) -> PolicyResult:
    evaluator = PolicyEvaluator(db)
    return await evaluator.evaluate_document_access(identity, document, folder)


async def evaluate_chunk_access(
    db: AsyncSession,
    identity: Optional[IdentityContext],
    chunk: Chunk,
) -> PolicyResult:
    evaluator = PolicyEvaluator(db)
    return await evaluator.evaluate_chunk_access(identity, chunk)