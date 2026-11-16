from typing import List
from .chunker import Chunk

class ACLTagger:
    ROLE_HIERARCHY = ["member", "admin", "owner"]

    def __init__(self, tenant_roles: List[str] = None):
        self.tenant_roles = tenant_roles or self.ROLE_HIERARCHY

    def _get_allowed_roles(self, sensitivity: int) -> List[str]:
        if sensitivity in [0, 1]:  # Public, Internal
            return self.tenant_roles.copy()
        elif sensitivity == 3:  # Restricted
            return ["admin", "owner"]
        else:  # Confidential (2)
            return []

    def _get_allowed_groups(self, sensitivity: int, department: str) -> List[str]:
        if sensitivity == 2:  # Confidential - department group access only
            return [department]
        return []

    def tag(self, chunks: List[Chunk], document_sensitivity: int, department: str) -> List[Chunk]:
        allowed_roles = self._get_allowed_roles(document_sensitivity)
        allowed_groups = self._get_allowed_groups(document_sensitivity, department)

        for chunk in chunks:
            chunk.sensitivity = document_sensitivity
            chunk.allowed_roles = allowed_roles.copy()
            chunk.allowed_groups = allowed_groups.copy()
            chunk.allowed_users = []
            chunk.denied_users = []
            chunk.acl_version = 1
        return chunks