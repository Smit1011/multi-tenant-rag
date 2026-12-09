import pytest
from rag.retrieval.acl_filter import filter_chunks, QueryIdentity

class TestACLFilter:
    """Test ACL filter with all role×clearance×group×user combinations"""
    
    # Test data fixtures
    @pytest.fixture
    def public_chunk(self):
        return {
            "tenant_id": "acme",
            "sensitivity": 0,
            "allowed_roles": ["member", "admin", "owner"],
            "allowed_groups": [],
            "allowed_users": [],
            "denied_users": [],
        }
    
    @pytest.fixture
    def internal_chunk(self):
        return {
            "tenant_id": "acme",
            "sensitivity": 1,
            "allowed_roles": ["member", "admin", "owner"],
            "allowed_groups": [],
            "allowed_users": [],
            "denied_users": [],
        }
    
    @pytest.fixture
    def confidential_chunk(self):
        return {
            "tenant_id": "acme",
            "sensitivity": 2,
            "allowed_roles": [],
            "allowed_groups": ["marketing"],
            "allowed_users": [],
            "denied_users": [],
        }
    
    @pytest.fixture
    def restricted_chunk(self):
        return {
            "tenant_id": "acme",
            "sensitivity": 3,
            "allowed_roles": ["admin", "owner"],
            "allowed_groups": [],
            "allowed_users": ["alice-user-id"],
            "denied_users": [],
        }
    
    @pytest.fixture
    def malformed_chunk_empty_acl(self):
        return {
            "tenant_id": "acme",
            "sensitivity": 1,
            "allowed_roles": [],
            "allowed_groups": [],
            "allowed_users": [],
            "denied_users": [],
        }

    # Identity fixtures
    @pytest.fixture
    def admin_user(self):
        return QueryIdentity(user_id="u1", tenant_id="acme", role="admin", clearance=3, groups=["eng"])
    
    @pytest.fixture
    def member_user(self):
        return QueryIdentity(user_id="u2", tenant_id="acme", role="member", clearance=1, groups=["finance"])
    
    @pytest.fixture
    def marketing_user(self):
        return QueryIdentity(user_id="u3", tenant_id="acme", role="member", clearance=2, groups=["marketing"])
    
    @pytest.fixture
    def alice_user(self):
        return QueryIdentity(user_id="alice-user-id", tenant_id="acme", role="member", clearance=3, groups=["hr"])
    
    @pytest.fixture
    def cross_tenant_user(self):
        return QueryIdentity(user_id="u4", tenant_id="globex", role="member", clearance=1, groups=["finance"])

    # === Public (0) Tests ===
    def test_public_all_roles_allowed(self, public_chunk, admin_user, member_user):
        auth, _ = filter_chunks([public_chunk], admin_user, k=5)
        assert len(auth) == 1
        auth, _ = filter_chunks([public_chunk], member_user, k=5)
        assert len(auth) == 1

    # === Internal (1) Tests ===
    def test_internal_all_roles_allowed(self, internal_chunk, admin_user, member_user):
        auth, _ = filter_chunks([internal_chunk], admin_user, k=5)
        assert len(auth) == 1
        auth, _ = filter_chunks([internal_chunk], member_user, k=5)
        assert len(auth) == 1

    def test_internal_cross_tenant_blocked(self, internal_chunk, cross_tenant_user):
        auth, blocked = filter_chunks([internal_chunk], cross_tenant_user, k=5)
        assert len(auth) == 0
        assert blocked == 1

    # === Confidential (2) Tests ===
    def test_confidential_group_match_allowed(self, confidential_chunk, marketing_user):
        auth, _ = filter_chunks([confidential_chunk], marketing_user, k=5)
        assert len(auth) == 1

    def test_confidential_group_mismatch_blocked(self, confidential_chunk, member_user):
        auth, blocked = filter_chunks([confidential_chunk], member_user, k=5)
        assert len(auth) == 0
        assert blocked == 1

    def test_confidential_cross_tenant_blocked(self, confidential_chunk, cross_tenant_user):
        auth, blocked = filter_chunks([confidential_chunk], cross_tenant_user, k=5)
        assert len(auth) == 0
        assert blocked == 1

    # === Restricted (3) Tests ===
    def test_restricted_admin_allowed(self, restricted_chunk, admin_user):
        auth, _ = filter_chunks([restricted_chunk], admin_user, k=5)
        assert len(auth) == 1

    def test_restricted_member_blocked(self, restricted_chunk, member_user):
        auth, blocked = filter_chunks([restricted_chunk], member_user, k=5)
        assert len(auth) == 0
        assert blocked == 1

    def test_restricted_explicit_user_allowed(self, restricted_chunk, alice_user):
        auth, _ = filter_chunks([restricted_chunk], alice_user, k=5)
        assert len(auth) == 1

    def test_restricted_cross_tenant_blocked(self, restricted_chunk, cross_tenant_user):
        auth, blocked = filter_chunks([restricted_chunk], cross_tenant_user, k=5)
        assert len(auth) == 0
        assert blocked == 1

    # === Empty ACL Bypass Tests ===
    def test_empty_acl_internal_allowed_via_default(self, malformed_chunk_empty_acl, member_user):
        """Internal chunk with empty ACL should use default roles (member allowed)"""
        auth, blocked = filter_chunks([malformed_chunk_empty_acl], member_user, k=5)
        assert len(auth) == 1
        assert blocked == 0

    def test_empty_acl_public_allowed_via_default(self, member_user):
        """Public chunk with empty ACL should use default roles"""
        public_no_acl = {
            "tenant_id": "acme",
            "sensitivity": 0,
            "allowed_roles": [],
            "allowed_groups": [],
            "allowed_users": [],
            "denied_users": [],
        }
        auth, _ = filter_chunks([public_no_acl], member_user, k=5)
        assert len(auth) == 1

    # === Deny Precedence Tests ===
    def test_deny_overrides_allow(self, restricted_chunk):
        """Explicit deny should override role/group allow"""
        denied_user = QueryIdentity(
            user_id="alice-user-id",
            tenant_id="acme",
            role="admin",
            clearance=3,
            groups=["engineering"]
        )
        chunk = restricted_chunk.copy()
        chunk["denied_users"] = ["alice-user-id"]
        auth, blocked = filter_chunks([chunk], denied_user, k=5)
        assert len(auth) == 0
        assert blocked == 1

    # === k-limit Tests ===
    def test_k_limit_respected(self, public_chunk):
        """Should return at most k chunks"""
        chunks = [public_chunk] * 10
        auth, _ = filter_chunks(chunks, QueryIdentity(
            user_id="u1", tenant_id="acme", role="member", clearance=1, groups=[]
        ), k=3)
        assert len(auth) == 3

    # === Clearance Ceiling Tests ===
    @pytest.mark.parametrize("clearance,expected", [
        (0, 0),  # Public only - member blocked by role (admin/owner only)
        (1, 0),  # Internal - member blocked by role
        (2, 0),  # Confidential - member blocked by role
        (3, 1),  # Restricted - member ALLOWED with clearance 3 (clearance overrides role)
    ])
    def test_clearance_ceiling_member_blocked_by_role(self, restricted_chunk, clearance, expected):
        user = QueryIdentity(
            user_id="u1", tenant_id="acme", role="member", 
            clearance=clearance, groups=[]
        )
        auth, _ = filter_chunks([restricted_chunk], user, k=5)
        assert len(auth) == expected

    @pytest.mark.parametrize("clearance,expected", [
        (0, 0),  # Public only - admin blocked by clearance
        (1, 0),  # Internal - admin blocked by clearance
        (2, 0),  # Confidential - admin blocked by clearance
        (3, 1),  # Restricted - admin allowed (clearance 3 + role admin)
    ])
    def test_clearance_ceiling_admin(self, restricted_chunk, clearance, expected):
        admin = QueryIdentity(
            user_id="u1", tenant_id="acme", role="admin", 
            clearance=clearance, groups=[]
        )
        auth, _ = filter_chunks([restricted_chunk], admin, k=5)
        assert len(auth) == expected

    # === Explicit User Allow Tests ===
    def test_explicit_user_allow_overrides_role(self, restricted_chunk):
        """Explicit user allow should override role restriction"""
        restricted_chunk["allowed_users"] = ["bob-user-id"]
        restricted_chunk["allowed_roles"] = ["admin", "owner"]
        
        # Bob is member but explicitly allowed
        bob = QueryIdentity(user_id="bob-user-id", tenant_id="acme", role="member", clearance=3, groups=[])
        auth, _ = filter_chunks([restricted_chunk], bob, k=5)
        assert len(auth) == 1

    # === Deny Overrides User Allow Tests ===
    def test_deny_overrides_user_allow(self, restricted_chunk):
        """Explicit deny should override explicit user allow"""
        restricted_chunk["allowed_users"] = ["alice-user-id"]
        restricted_chunk["denied_users"] = ["alice-user-id"]
        
        alice = QueryIdentity(user_id="alice-user-id", tenant_id="acme", role="admin", clearance=3, groups=[])
        auth, blocked = filter_chunks([restricted_chunk], alice, k=5)
        assert len(auth) == 0
        assert blocked == 1