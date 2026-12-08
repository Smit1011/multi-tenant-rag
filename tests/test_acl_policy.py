from __future__ import annotations

import pytest
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import (
    Document,
    DocumentACL,
    DocumentStatus,
    ACLPrincipalType,
    ACLPermission,
    SensitivityLevel,
)
from app.models.folder import Folder
from app.models.chunk import Chunk
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.models.group import Group, GroupMember
from app.services.identity import IdentityContext
from app.services.policy import PolicyEvaluator, evaluate_document_access, evaluate_chunk_access
from app.core.security import hash_password
from app.db.session import set_tenant_context


class TestSensitivityMatrix:
    """Test all 16 combinations of user clearance vs document sensitivity."""

    @pytest.fixture
    async def setup_identity_and_doc(self, db: AsyncSession, tenant: Tenant):
        user_id = uuid4()
        user = User(
            id=user_id,
            email=f"user_{user_id.hex[:8]}@example.com",
            password_hash=hash_password("Pass@123"),
            is_active=True,
        )
        db.add(user)
        await db.flush()

        def make_member(clearance: int):
            return TenantMember(
                id=uuid4(),
                tenant_id=tenant.id,
                user_id=user_id,
                role=MemberRole.member,
                clearance=clearance,
                status=MemberStatus.active,
            )

        def make_doc(sensitivity: int):
            return Document(
                id=uuid4(),
                tenant_id=tenant.id,
                title="Test Doc",
                filename="test.txt",
                mime_type="text/plain",
                size_bytes=100,
                sha256="a" * 64,
                storage_path="/test",
                sensitivity=sensitivity,
                owner_id=user_id,
                status=DocumentStatus.ready.value,
            )

        return user_id, make_member, make_doc

    @pytest.mark.parametrize("clearance,sensitivity,expected_allowed", [
        (0, 0, True),
        (0, 1, False),
        (0, 2, False),
        (0, 3, False),
        (1, 0, True),
        (1, 1, True),
        (1, 2, False),
        (1, 3, False),
        (2, 0, True),
        (2, 1, True),
        (2, 2, True),
        (2, 3, False),
        (3, 0, True),
        (3, 1, True),
        (3, 2, True),
        (3, 3, True),
    ])
    async def test_clearance_vs_sensitivity(
        self, db: AsyncSession, tenant: Tenant, setup_identity_and_doc, clearance, sensitivity, expected_allowed
    ):
        user_id, make_member, make_doc = setup_identity_and_doc

        member = make_member(clearance)
        db.add(member)
        document = make_doc(sensitivity)
        db.add(document)
        await db.flush()

        identity = IdentityContext(
            user_id=user_id,
            tenant_id=tenant.id,
            tenant_slug=tenant.slug,
            tenant_name=tenant.name,
            email=f"user_{user_id.hex[:8]}@example.com",
            full_name=None,
            roles=["member"],
            groups=[],
            clearance=clearance,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )

        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, document)

        assert result.sensitivity_ok == expected_allowed, f"clearance={clearance}, sensitivity={sensitivity}"
        if not expected_allowed:
            assert result.applicable_rule == "clearance_insufficient"
            assert not result.allowed


class TestTenantIsolation:
    """Test cross-tenant access scenarios."""

    @pytest.fixture
    async def two_tenants_with_users(self, db: AsyncSession):
        user_a = User(id=uuid4(), email="usera@example.com", password_hash=hash_password("Pass@123"), is_active=True)
        user_b = User(id=uuid4(), email="userb@example.com", password_hash=hash_password("Pass@123"), is_active=True)
        db.add_all([user_a, user_b])
        await db.flush()

        tenant_a = Tenant(id=uuid4(), name="Tenant A", slug="tenant-a", status="active")
        await set_tenant_context(db, tenant_a.id)
        db.add(tenant_a)
        await db.flush()

        member_a = TenantMember(id=uuid4(), tenant_id=tenant_a.id, user_id=user_a.id, role=MemberRole.member, clearance=1, status=MemberStatus.active)
        doc_a = Document(id=uuid4(), tenant_id=tenant_a.id, title="Doc A", filename="a.txt", mime_type="text/plain", size_bytes=100, sha256="a" * 64, storage_path="/a", sensitivity=0, owner_id=user_a.id, status=DocumentStatus.ready.value)
        db.add_all([member_a, doc_a])
        await db.flush()

        tenant_b = Tenant(id=uuid4(), name="Tenant B", slug="tenant-b", status="active")
        await set_tenant_context(db, tenant_b.id)
        db.add(tenant_b)
        await db.flush()

        member_b = TenantMember(id=uuid4(), tenant_id=tenant_b.id, user_id=user_b.id, role=MemberRole.member, clearance=1, status=MemberStatus.active)
        doc_b = Document(id=uuid4(), tenant_id=tenant_b.id, title="Doc B", filename="b.txt", mime_type="text/plain", size_bytes=100, sha256="b" * 64, storage_path="/b", sensitivity=0, owner_id=user_b.id, status=DocumentStatus.ready.value)
        db.add_all([member_b, doc_b])
        await db.flush()

        return tenant_a, tenant_b, user_a, user_b, doc_a, doc_b

    async def test_tenant_a_user_accesses_tenant_a_doc(self, db: AsyncSession, two_tenants_with_users):
        tenant_a, tenant_b, user_a, user_b, doc_a, doc_b = two_tenants_with_users

        identity = IdentityContext(
            user_id=user_a.id,
            tenant_id=tenant_a.id,
            tenant_slug=tenant_a.slug,
            tenant_name=tenant_a.name,
            email=user_a.email,
            full_name=None,
            roles=["member"],
            groups=[],
            clearance=1,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )

        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc_a)
        assert result.tenant_ok is True
        assert result.sensitivity_ok is True

    async def test_tenant_a_user_accesses_tenant_b_doc(self, db: AsyncSession, two_tenants_with_users):
        tenant_a, tenant_b, user_a, user_b, doc_a, doc_b = two_tenants_with_users

        identity = IdentityContext(
            user_id=user_a.id,
            tenant_id=tenant_a.id,
            tenant_slug=tenant_a.slug,
            tenant_name=tenant_a.name,
            email=user_a.email,
            full_name=None,
            roles=["member"],
            groups=[],
            clearance=1,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )

        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc_b)
        assert result.tenant_ok is False
        assert result.applicable_rule == "tenant_mismatch"
        assert not result.allowed

    async def test_tenant_b_user_accesses_tenant_a_doc(self, db: AsyncSession, two_tenants_with_users):
        tenant_a, tenant_b, user_a, user_b, doc_a, doc_b = two_tenants_with_users

        identity = IdentityContext(
            user_id=user_b.id,
            tenant_id=tenant_b.id,
            tenant_slug=tenant_b.slug,
            tenant_name=tenant_b.name,
            email=user_b.email,
            full_name=None,
            roles=["member"],
            groups=[],
            clearance=1,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )

        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc_a)
        assert result.tenant_ok is False
        assert result.applicable_rule == "tenant_mismatch"
        assert not result.allowed

    async def test_user_with_two_tenant_memberships(self, db: AsyncSession, two_tenants_with_users):
        tenant_a, tenant_b, user_a, user_b, doc_a, doc_b = two_tenants_with_users

        await set_tenant_context(db, tenant_a.id)
        member_a2 = TenantMember(id=uuid4(), tenant_id=tenant_a.id, user_id=user_b.id, role=MemberRole.member, clearance=1, status=MemberStatus.active)
        db.add(member_a2)
        await db.flush()

        identity = IdentityContext(
            user_id=user_b.id,
            tenant_id=tenant_a.id,
            tenant_slug=tenant_a.slug,
            tenant_name=tenant_a.name,
            email=user_b.email,
            full_name=None,
            roles=["member"],
            groups=[],
            clearance=1,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )

        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc_a)
        assert result.tenant_ok is True
        assert result.sensitivity_ok is True


class TestACLTruthTable:
    """Test ACL allow/deny precedence rules."""

    @pytest.fixture
    async def setup_acl_scenario(self, db: AsyncSession, tenant: Tenant):
        user_id = uuid4()
        user = User(id=user_id, email="acluser@example.com", password_hash=hash_password("Pass@123"), is_active=True)
        db.add(user)
        await db.flush()

        member = TenantMember(id=uuid4(), tenant_id=tenant.id, user_id=user_id, role=MemberRole.member, clearance=3, status=MemberStatus.active)
        db.add(member)

        doc = Document(id=uuid4(), tenant_id=tenant.id, title="ACL Doc", filename="acl.txt", mime_type="text/plain", size_bytes=100, sha256="c" * 64, storage_path="/c", sensitivity=0, owner_id=user_id, status=DocumentStatus.ready.value)
        db.add(doc)
        await db.flush()

        return user_id, doc

    async def test_explicit_user_allow(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True
        assert result.applicable_rule == "user_allow"

    async def test_explicit_user_deny(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.deny)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "user_deny"

    async def test_role_allow(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        role_acl_id = uuid4()
        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.role, principal_id=role_acl_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=[str(role_acl_id)], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True
        assert result.applicable_rule == "role_allow"

    async def test_role_not_allowed(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        other_role_id = uuid4()
        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.role, principal_id=other_role_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "default_deny"

    async def test_group_allow(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        group = Group(id=uuid4(), tenant_id=tenant.id, name="Test Group")
        db.add(group)
        group_member = GroupMember(id=uuid4(), group_id=group.id, user_id=user_id, tenant_id=tenant.id)
        db.add(group_member)

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.group, principal_id=group.id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=["Test Group"], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True
        assert result.applicable_rule == "group_allow"

    async def test_group_not_member(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        group = Group(id=uuid4(), tenant_id=tenant.id, name="Test Group")
        db.add(group)

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.group, principal_id=group.id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "default_deny"

    async def test_group_deny(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        group = Group(id=uuid4(), tenant_id=tenant.id, name="Deny Group")
        db.add(group)
        group_member = GroupMember(id=uuid4(), group_id=group.id, user_id=user_id, tenant_id=tenant.id)
        db.add(group_member)

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.group, principal_id=group.id, permission=ACLPermission.deny)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=["Deny Group"], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "group_deny"

    async def test_user_allow_plus_group_deny(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        group = Group(id=uuid4(), tenant_id=tenant.id, name="Deny Group")
        db.add(group)
        group_member = GroupMember(id=uuid4(), group_id=group.id, user_id=user_id, tenant_id=tenant.id)
        db.add(group_member)

        acl_allow = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        acl_deny = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.group, principal_id=group.id, permission=ACLPermission.deny)
        db.add_all([acl_allow, acl_deny])
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=["Deny Group"], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "group_deny"

    async def test_user_deny_plus_group_allow(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        group = Group(id=uuid4(), tenant_id=tenant.id, name="Allow Group")
        db.add(group)
        group_member = GroupMember(id=uuid4(), group_id=group.id, user_id=user_id, tenant_id=tenant.id)
        db.add(group_member)

        acl_deny = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.deny)
        acl_allow = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.group, principal_id=group.id, permission=ACLPermission.allow)
        db.add_all([acl_deny, acl_allow])
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=["Allow Group"], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "user_deny"

    async def test_role_allow_plus_user_deny(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        role_acl_id = uuid4()
        acl_role = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.role, principal_id=role_acl_id, permission=ACLPermission.allow)
        acl_user = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.deny)
        db.add_all([acl_role, acl_user])
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=[str(role_acl_id)], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "user_deny"

    async def test_owner_role_cannot_override_explicit_deny(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        # User is an owner of the tenant, but has an explicit deny on this document
        acl_user = DocumentACL(
            document_id=doc.id,
            tenant_id=tenant.id,
            principal_type=ACLPrincipalType.user,
            principal_id=user_id,
            permission=ACLPermission.deny,
        )
        db.add(acl_user)
        await db.flush()

        identity = IdentityContext(
            user_id=user_id,
            tenant_id=tenant.id,
            tenant_slug=tenant.slug,
            tenant_name=tenant.name,
            email="owner@example.com",
            full_name=None,
            roles=["owner"],
            groups=[],
            clearance=3,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "user_deny"

        # Canonical tenant admin role also cannot override explicit deny
        admin_identity = IdentityContext(
            user_id=user_id,
            tenant_id=tenant.id,
            tenant_slug=tenant.slug,
            tenant_name=tenant.name,
            email="admin@example.com",
            full_name=None,
            roles=["admin"],
            groups=[],
            clearance=3,
            membership_status="active",
            acl_version=1,
            permission_version=1,
            is_active=True,
        )
        result_admin = await evaluator.evaluate_document_access(admin_identity, doc)
        assert result_admin.allowed is False
        assert result_admin.applicable_rule == "user_deny"

    async def test_no_matching_acl_entry(self, db: AsyncSession, tenant: Tenant, setup_acl_scenario):
        user_id, doc = setup_acl_scenario

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="acluser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "default_deny"


class TestDefaultDeny:
    """Test default-deny behavior."""

    @pytest.fixture
    async def setup_default_deny(self, db: AsyncSession, tenant: Tenant):
        user_id = uuid4()
        user = User(id=user_id, email="denyuser@example.com", password_hash=hash_password("Pass@123"), is_active=True)
        db.add(user)
        await db.flush()

        member = TenantMember(id=uuid4(), tenant_id=tenant.id, user_id=user_id, role=MemberRole.member, clearance=3, status=MemberStatus.active)
        db.add(member)

        doc = Document(id=uuid4(), tenant_id=tenant.id, title="Deny Doc", filename="deny.txt", mime_type="text/plain", size_bytes=100, sha256="d" * 64, storage_path="/d", sensitivity=0, owner_id=user_id, status=DocumentStatus.ready.value)
        db.add(doc)
        await db.flush()

        return user_id, doc

    async def test_no_matching_grant_results_in_denial(self, db: AsyncSession, tenant: Tenant, setup_default_deny):
        user_id, doc = setup_default_deny

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="denyuser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "default_deny"

    async def test_empty_acl_metadata_does_not_grant(self, db: AsyncSession, tenant: Tenant, setup_default_deny):
        user_id, doc = setup_default_deny

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=uuid4(), permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="denyuser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "default_deny"

    async def test_missing_identity_results_in_denial(self, db: AsyncSession, tenant: Tenant, setup_default_deny):
        user_id, doc = setup_default_deny

        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(None, doc)
        assert result.allowed is False
        assert result.applicable_rule == "default_deny"

    async def test_missing_tenant_context_results_in_denial(self, db: AsyncSession, tenant: Tenant, setup_default_deny):
        user_id, doc = setup_default_deny

        identity = IdentityContext(user_id=user_id, tenant_id=uuid4(), tenant_slug="other", tenant_name="Other", email="denyuser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False
        assert result.applicable_rule == "tenant_mismatch"

    async def test_invalid_principal_type_does_not_grant(self, db: AsyncSession, tenant: Tenant, setup_default_deny):
        user_id, doc = setup_default_deny

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type="invalid", principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="denyuser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is False

    async def test_inactive_membership_rejected(self, db: AsyncSession, tenant: Tenant, setup_default_deny):
        user_id, doc = setup_default_deny

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        for status in (MemberStatus.inactive.value, MemberStatus.pending.value):
            identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email="denyuser@example.com", full_name=None, roles=["member"], groups=[], clearance=3, membership_status=status, acl_version=1, permission_version=1, is_active=True)
            evaluator = PolicyEvaluator(db)
            result = await evaluator.evaluate_document_access(identity, doc)
            assert result.allowed is False
            assert result.applicable_rule == "membership_inactive"


class TestRevocation:
    """Test revocation scenarios."""

    @pytest.fixture
    async def setup_revocation(self, db: AsyncSession, tenant: Tenant):
        user_id = uuid4()
        user = User(id=user_id, email="revokeuser@example.com", password_hash=hash_password("Pass@123"), is_active=True)
        db.add(user)
        await db.flush()

        member = TenantMember(id=uuid4(), tenant_id=tenant.id, user_id=user_id, role=MemberRole.member, clearance=3, status=MemberStatus.active)
        db.add(member)

        group = Group(id=uuid4(), tenant_id=tenant.id, name="Revoke Group")
        db.add(group)

        doc = Document(id=uuid4(), tenant_id=tenant.id, title="Revoke Doc", filename="revoke.txt", mime_type="text/plain", size_bytes=100, sha256="e" * 64, storage_path="/e", sensitivity=0, owner_id=user_id, status=DocumentStatus.ready.value)
        db.add(doc)
        await db.flush()

        return user_id, user, member, group, doc

    async def test_removing_user_from_group_removes_access(self, db: AsyncSession, tenant: Tenant, setup_revocation):
        user_id, user, member, group, doc = setup_revocation

        group_member = GroupMember(id=uuid4(), group_id=group.id, user_id=user_id, tenant_id=tenant.id)
        db.add(group_member)

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.group, principal_id=group.id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=["Revoke Group"], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True

        await db.delete(group_member)
        await db.flush()

        identity2 = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        result2 = await evaluator.evaluate_document_access(identity2, doc)
        assert result2.allowed is False

    async def test_removing_tenant_membership_removes_access(self, db: AsyncSession, tenant: Tenant, setup_revocation):
        user_id, user, member, group, doc = setup_revocation

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True

        member.status = MemberStatus.inactive
        member.deleted_at = datetime.now(timezone.utc)
        await db.flush()

        identity_revoked = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="inactive", acl_version=1, permission_version=1, is_active=True)
        result2 = await evaluator.evaluate_document_access(identity_revoked, doc)
        assert result2.allowed is False

    async def test_changing_user_clearance_takes_effect(self, db: AsyncSession, tenant: Tenant, setup_revocation):
        user_id, user, member, group, doc = setup_revocation

        doc.sensitivity = 2
        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity_high = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity_high, doc)
        assert result.allowed is True

        identity_low = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=1, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        result2 = await evaluator.evaluate_document_access(identity_low, doc)
        assert result2.allowed is False
        assert result2.applicable_rule == "clearance_insufficient"

    async def test_changing_document_acl_takes_effect(self, db: AsyncSession, tenant: Tenant, setup_revocation):
        user_id, user, member, group, doc = setup_revocation

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True

        acl.permission = ACLPermission.deny
        await db.flush()

        result2 = await evaluator.evaluate_document_access(identity, doc)
        assert result2.allowed is False
        assert result2.applicable_rule == "user_deny"

    async def test_increasing_document_sensitivity_takes_effect(self, db: AsyncSession, tenant: Tenant, setup_revocation):
        user_id, user, member, group, doc = setup_revocation

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=2, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True

        doc.sensitivity = 3
        await db.flush()

        result2 = await evaluator.evaluate_document_access(identity, doc)
        assert result2.allowed is False
        assert result2.applicable_rule == "clearance_insufficient"

    async def test_revoking_role_cannot_bypass_with_stale_data(self, db: AsyncSession, tenant: Tenant, setup_revocation):
        user_id, user, member, group, doc = setup_revocation

        role_acl_id = uuid4()
        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.role, principal_id=role_acl_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=[str(role_acl_id)], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc)
        assert result.allowed is True

        identity2 = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        result2 = await evaluator.evaluate_document_access(identity2, doc)
        assert result2.allowed is False
        assert result2.applicable_rule == "default_deny"


class TestChunkAccess:
    """Test chunk-level access control."""

    @pytest.fixture
    async def setup_chunk(self, db: AsyncSession, tenant: Tenant):
        user_id = uuid4()
        user = User(id=user_id, email="chunkuser@example.com", password_hash=hash_password("Pass@123"), is_active=True)
        db.add(user)
        await db.flush()

        member = TenantMember(id=uuid4(), tenant_id=tenant.id, user_id=user_id, role=MemberRole.member, clearance=3, status=MemberStatus.active)
        db.add(member)

        doc = Document(id=uuid4(), tenant_id=tenant.id, title="Chunk Doc", filename="chunk.txt", mime_type="text/plain", size_bytes=100, sha256="f" * 64, storage_path="/f", sensitivity=0, owner_id=user_id, status=DocumentStatus.ready.value)
        db.add(doc)
        await db.flush()

        chunk = Chunk(id=uuid4(), document_id=doc.id, tenant_id=tenant.id, chunk_index=0, content="test chunk", content_hash="hash", embedding=[0.1] * 2560, allowed_roles=[], allowed_groups=[], allowed_users=[], denied_users=[], sensitivity=0, acl_version=1)
        db.add(chunk)
        await db.flush()

        return user_id, user, doc, chunk

    async def test_chunk_user_allow(self, db: AsyncSession, tenant: Tenant, setup_chunk):
        user_id, user, doc, chunk = setup_chunk

        chunk.allowed_users = [user_id]
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_chunk_access(identity, chunk)
        assert result.allowed is True
        assert result.applicable_rule == "chunk_user_allow"

    async def test_chunk_user_deny_overrides_allow(self, db: AsyncSession, tenant: Tenant, setup_chunk):
        user_id, user, doc, chunk = setup_chunk

        chunk.allowed_users = [user_id]
        chunk.denied_users = [user_id]
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_chunk_access(identity, chunk)
        assert result.allowed is False
        assert result.applicable_rule == "chunk_user_deny"

    async def test_chunk_group_allow(self, db: AsyncSession, tenant: Tenant, setup_chunk):
        user_id, user, doc, chunk = setup_chunk

        group = Group(id=uuid4(), tenant_id=tenant.id, name="Chunk Group")
        db.add(group)
        group_member = GroupMember(id=uuid4(), group_id=group.id, user_id=user_id, tenant_id=tenant.id)
        db.add(group_member)
        await db.flush()

        chunk.allowed_groups = [group.id]
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=["Chunk Group"], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_chunk_access(identity, chunk)
        assert result.allowed is True
        assert result.applicable_rule == "chunk_group_allow"

    async def test_chunk_role_allow(self, db: AsyncSession, tenant: Tenant, setup_chunk):
        user_id, user, doc, chunk = setup_chunk

        role_id = uuid4()
        chunk.allowed_roles = [str(role_id)]
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=[str(role_id)], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_chunk_access(identity, chunk)
        assert result.allowed is True
        assert result.applicable_rule == "chunk_role_allow"

    async def test_chunk_sensitivity_check(self, db: AsyncSession, tenant: Tenant, setup_chunk):
        user_id, user, doc, chunk = setup_chunk

        chunk.sensitivity = 2
        await db.flush()

        identity_high = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_chunk_access(identity_high, chunk)
        assert result.sensitivity_ok is True
        assert result.allowed is False
        assert result.applicable_rule == "default_deny"

        identity_low = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=1, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        result2 = await evaluator.evaluate_chunk_access(identity_low, chunk)
        assert result2.sensitivity_ok is False
        assert result2.allowed is False
        assert result2.applicable_rule == "clearance_insufficient"


class TestFolderSensitivityInheritance:
    """Test folder sensitivity inheritance."""

    @pytest.fixture
    async def setup_folder_hierarchy(self, db: AsyncSession, tenant: Tenant):
        user_id = uuid4()
        user = User(id=user_id, email="folderuser@example.com", password_hash=hash_password("Pass@123"), is_active=True)
        db.add(user)
        await db.flush()

        member = TenantMember(id=uuid4(), tenant_id=tenant.id, user_id=user_id, role=MemberRole.member, clearance=3, status=MemberStatus.active)
        db.add(member)

        folder1 = Folder(id=uuid4(), tenant_id=tenant.id, name="Parent", path="/parent", sensitivity=1, created_by=user_id)
        db.add(folder1)
        await db.flush()

        folder2 = Folder(id=uuid4(), tenant_id=tenant.id, parent_id=folder1.id, name="Child", path="/parent/child", sensitivity=2, created_by=user_id)
        db.add(folder2)
        await db.flush()

        doc = Document(id=uuid4(), tenant_id=tenant.id, folder_id=folder2.id, title="Folder Doc", filename="folder.txt", mime_type="text/plain", size_bytes=100, sha256="g" * 64, storage_path="/g", sensitivity=0, owner_id=user_id, status=DocumentStatus.ready.value)
        db.add(doc)
        await db.flush()

        return user_id, user, folder1, folder2, doc

    async def test_document_inherits_strictest_folder_sensitivity(self, db: AsyncSession, tenant: Tenant, setup_folder_hierarchy):
        user_id, user, folder1, folder2, doc = setup_folder_hierarchy

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=1, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc, folder2)
        assert result.allowed is False
        assert result.applicable_rule == "clearance_insufficient"

    async def test_document_inherits_strictest_ancestor_folder_sensitivity(self, db: AsyncSession, tenant: Tenant, setup_folder_hierarchy):
        user_id, user, folder1, folder2, doc = setup_folder_hierarchy

        # Make parent stricter (restricted=3) than child (internal=1) and doc (public=0)
        folder1.sensitivity = 3
        folder2.sensitivity = 1
        doc.sensitivity = 0
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=2, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc, folder2)
        assert result.allowed is False
        assert result.applicable_rule == "clearance_insufficient"

    async def test_higher_clearance_accesses_stricter_folder(self, db: AsyncSession, tenant: Tenant, setup_folder_hierarchy):
        user_id, user, folder1, folder2, doc = setup_folder_hierarchy

        acl = DocumentACL(document_id=doc.id, tenant_id=tenant.id, principal_type=ACLPrincipalType.user, principal_id=user_id, permission=ACLPermission.allow)
        db.add(acl)
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=2, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc, folder2)
        assert result.allowed is True

    async def test_cross_tenant_folder_rejected(self, db: AsyncSession, tenant: Tenant, setup_folder_hierarchy):
        user_id, user, folder1, folder2, doc = setup_folder_hierarchy

        other_tenant = Tenant(id=uuid4(), name="Other", slug="other", status="active")
        await set_tenant_context(db, other_tenant.id)
        db.add(other_tenant)
        await db.flush()

        cross_folder = Folder(id=uuid4(), tenant_id=other_tenant.id, name="Cross", path="/cross", sensitivity=0, created_by=user_id)
        db.add(cross_folder)
        await db.flush()

        await set_tenant_context(db, tenant.id)
        doc.folder_id = cross_folder.id
        await db.flush()

        identity = IdentityContext(user_id=user_id, tenant_id=tenant.id, tenant_slug=tenant.slug, tenant_name=tenant.name, email=user.email, full_name=None, roles=["member"], groups=[], clearance=3, membership_status="active", acl_version=1, permission_version=1, is_active=True)
        evaluator = PolicyEvaluator(db)
        result = await evaluator.evaluate_document_access(identity, doc, cross_folder)
        assert result.allowed is False
        assert result.applicable_rule == "tenant_mismatch"
        assert result.tenant_ok is False