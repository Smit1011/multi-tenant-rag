from __future__ import annotations

import threading
import time
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

import jwt

AUTH_KEY = "auth"
REFRESH_LOCK_KEY = "refresh_lock"
ME_KEY = "me"
PAGE_KEY = "current_page"
INVITE_TOKEN_KEY = "pending_invite_token"
COOKIE_NAME = "rag_refresh_token"
PENDING_COOKIE_SYNC_KEY = "pending_cookie_sync"
PENDING_COOKIE_CLEAR_KEY = "pending_cookie_clear"
COOKIE_RESTORE_ATTEMPTED_KEY = "cookie_restore_attempted"

TENANT_SCOPED_KEYS = (
    ME_KEY,
    "chat_messages",
    "conversation_id",
    "selected_doc_id",
    "selected_folder_id",
    "doc_page",
    "last_audit_verify",
)


@dataclass(frozen=True)
class RoleFlags:
    is_authenticated: bool
    is_superadmin: bool
    is_tenant_admin: bool
    is_member: bool
    role_label: str
    roles: tuple[str, ...]


def init_session(session: MutableMapping[str, Any]) -> None:
    """Initialize required Streamlit session state keys safely."""
    if REFRESH_LOCK_KEY not in session:
        session[REFRESH_LOCK_KEY] = threading.Lock()
    if "chat_messages" not in session:
        session["chat_messages"] = []
    if PAGE_KEY not in session:
        session[PAGE_KEY] = "Dashboard"


def decode_jwt_claims(token: str) -> dict[str, Any]:
    """Decode JWT payload without verifying signature.

    Used strictly for UI routing (roles) and proactive refresh timing (exp).
    All authorization decisions remain exclusively server-side.
    """
    try:
        payload = jwt.decode(
            token,
            options={"verify_signature": False, "verify_exp": False},
            algorithms=["HS256"],
        )
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def set_auth_tokens(session: MutableMapping[str, Any], token_data: dict[str, Any]) -> None:
    """Store authentication tokens strictly in server-side session state."""
    access_token = token_data["access_token"]
    refresh_token = token_data["refresh_token"]
    expires_in = int(token_data.get("expires_in", 900))
    claims = decode_jwt_claims(access_token)
    exp_claim = claims.get("exp")
    expires_at = (
        float(exp_claim)
        if isinstance(exp_claim, (int, float))
        else time.time() + expires_in
    )
    roles = tuple(str(r) for r in (claims.get("roles") or []))
    tenant_id = claims.get("tenant_id")

    session[AUTH_KEY] = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "roles": roles,
        "tenant_id": str(tenant_id) if tenant_id else None,
        "user_id": str(claims.get("sub")) if claims.get("sub") else None,
    }
    session[PENDING_COOKIE_SYNC_KEY] = True
    session.pop(PENDING_COOKIE_CLEAR_KEY, None)
    session[COOKIE_RESTORE_ATTEMPTED_KEY] = True


def clear_tenant_scoped_state(session: MutableMapping[str, Any]) -> None:
    """Purge all tenant-specific UI state to prevent cross-tenant leaks."""
    for key in TENANT_SCOPED_KEYS:
        session.pop(key, None)
    session["chat_messages"] = []


def clear_auth_session(session: MutableMapping[str, Any]) -> None:
    """Clear authentication tokens and all tenant-scoped state."""
    session.pop(AUTH_KEY, None)
    clear_tenant_scoped_state(session)
    session[PAGE_KEY] = "Dashboard"
    session[PENDING_COOKIE_CLEAR_KEY] = True
    session.pop(PENDING_COOKIE_SYNC_KEY, None)


def get_role_flags(session: MutableMapping[str, Any]) -> RoleFlags:
    """Return UI presentation flags derived from current session claims and /auth/me."""
    auth = session.get(AUTH_KEY)
    if not auth or not auth.get("access_token"):
        return RoleFlags(
            is_authenticated=False,
            is_superadmin=False,
            is_tenant_admin=False,
            is_member=False,
            role_label="anonymous",
            roles=(),
        )

    roles: tuple[str, ...] = tuple(auth.get("roles") or ())
    me = session.get(ME_KEY) or {}
    me_role = me.get("role")
    if me_role and me_role not in roles and "superadmin" not in roles:
        roles = (str(me_role),)

    is_superadmin = "superadmin" in roles
    is_tenant_admin = not is_superadmin and any(r in ("owner", "admin") for r in roles)
    is_member = not is_superadmin and not is_tenant_admin and bool(roles)

    if is_superadmin:
        role_label = "superadmin"
    elif "owner" in roles:
        role_label = "owner"
    elif "admin" in roles:
        role_label = "admin"
    elif roles:
        role_label = roles[0]
    else:
        role_label = "member"

    return RoleFlags(
        is_authenticated=True,
        is_superadmin=is_superadmin,
        is_tenant_admin=is_tenant_admin,
        is_member=is_member,
        role_label=role_label,
        roles=roles,
    )
