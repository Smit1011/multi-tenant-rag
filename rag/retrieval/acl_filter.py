from typing import List, Dict, Any
from dataclasses import dataclass

@dataclass
class QueryIdentity:
    user_id: str
    tenant_id: str
    role: str
    clearance: int
    groups: List[str]

def filter_chunks(candidates: List[Dict[str, Any]], identity: QueryIdentity, k: int) -> tuple[List[Dict[str, Any]], int]:
    authorized = []
    blocked = 0
    for chunk in candidates:
        if chunk.get('tenant_id') != identity.tenant_id:
            blocked += 1
            continue
        if chunk.get('sensitivity', 0) > identity.clearance:
            blocked += 1
            continue
        allowed_roles = chunk.get('allowed_roles', [])
        if allowed_roles and identity.role not in allowed_roles:
            blocked += 1
            continue
        allowed_groups = chunk.get('allowed_groups', [])
        if allowed_groups and not any(g in allowed_groups for g in identity.groups):
            blocked += 1
            continue
        if identity.user_id in chunk.get('denied_users', []):
            blocked += 1
            continue
        authorized.append(chunk)
        if len(authorized) >= k:
            break
    return authorized, blocked