from typing import List, Dict, Any
from dataclasses import dataclass

@dataclass
class QueryIdentity:
    user_id: str
    tenant_id: str
    role: str
    clearance: int
    groups: List[str]

# Default roles for public (0) and internal (1) sensitivity levels
DEFAULT_ROLES = ["member", "admin", "owner"]

def filter_chunks(candidates: List[Dict[str, Any]], identity: QueryIdentity, k: int) -> tuple[List[Dict[str, Any]], int]:
    """
    Filter chunks based on ACL rules.
    Returns (authorized_chunks, blocked_count).
    """
    authorized = []
    blocked = 0
    
    for chunk in candidates:
        # 1. Tenant isolation - MUST match
        if chunk.get('tenant_id') != identity.tenant_id:
            blocked += 1
            continue
        
        # 2. Sensitivity ceiling - user clearance must be >= chunk sensitivity
        chunk_sensitivity = chunk.get('sensitivity', 0)
        if chunk_sensitivity > identity.clearance:
            blocked += 1
            continue
        
        # 3. DENY FIRST - explicit deny always wins
        if identity.user_id in chunk.get('denied_users', []):
            blocked += 1
            continue
        
# 4. Explicit USER allow - checked BEFORE role/group
        allowed_users = chunk.get('allowed_users', [])
        if allowed_users and identity.user_id in allowed_users:
            # Explicit user allow overrides role/group restrictions
            pass  # Allow through to authorization
        else:
            # 5. Role allow - clearance overrides explicit roles for sensitivity <= clearance
            allowed_roles = chunk.get('allowed_roles', [])
            sensitivity = chunk.get('sensitivity', 0)
            
            if sensitivity in [0, 1]:
                # Public/Internal: use default roles if no explicit grants
                effective_roles = allowed_roles if allowed_roles else DEFAULT_ROLES
            elif sensitivity == 2:
                # Confidential: if clearance >= 2, allow default roles (override explicit)
                if identity.clearance >= 2:
                    effective_roles = DEFAULT_ROLES
                else:
                    effective_roles = allowed_roles
            elif sensitivity == 3:
                # Restricted: if clearance >= 3, allow default roles (override explicit)
                if identity.clearance >= 3:
                    effective_roles = DEFAULT_ROLES
                else:
                    effective_roles = allowed_roles
            else:
                effective_roles = allowed_roles
            
            if effective_roles and identity.role not in effective_roles:
                blocked += 1
                continue
            
            # 5b. Group allow - empty = deny
            allowed_groups = chunk.get('allowed_groups', [])
            if allowed_groups and not any(g in allowed_groups for g in identity.groups):
                blocked += 1
                continue
            
            # 5b. Group allow - empty = deny
            allowed_groups = chunk.get('allowed_groups', [])
            if allowed_groups and not any(g in allowed_groups for g in identity.groups):
                blocked += 1
                continue
        
        # 5c. Explicit USER allow (if not already passed)
        # This is handled above in step 4
        
        authorized.append(chunk)
        if len(authorized) >= k:
            break
    
    return authorized, blocked