from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from pydantic import BaseModel

_password_hash = PasswordHash((Argon2Hasher(),))

from app.core.config import get_settings


settings = get_settings()

ALGORITHM = settings.jwt_algorithm
SECRET_KEY = settings.jwt_secret_key
ACCESS_TOKEN_EXPIRE_MINUTES = settings.access_token_expire_minutes
REFRESH_TOKEN_EXPIRE_DAYS = settings.refresh_token_expire_days


class TokenPayload(BaseModel):
    sub: str
    tenant_id: str
    roles: list[str]
    groups: list[str]
    clearance: int
    membership_status: str
    acl_version: int
    permission_version: int
    type: str
    exp: int
    iat: int
    jti: str


class RefreshTokenPayload(BaseModel):
    sub: str
    tenant_id: str
    family_id: str
    type: str = "refresh"
    exp: int
    iat: int
    jti: str



def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _password_hash.verify(password, password_hash)
    except Exception:
        return False


def generate_token_hash() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.encode()).hexdigest()


def create_access_token(
    *,
    user_id: str,
    tenant_id: str,
    roles: list[str],
    groups: list[str],
    clearance: int,
    membership_status: str,
    acl_version: int,
    permission_version: int,
    expires_delta: timedelta | None = None,
) -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    jti = secrets.token_urlsafe(16)

    payload = TokenPayload(
        sub=user_id,
        tenant_id=tenant_id,
        roles=roles,
        groups=groups,
        clearance=clearance,
        membership_status=membership_status,
        acl_version=acl_version,
        permission_version=permission_version,
        type="access",
        exp=int(expire.timestamp()),
        iat=int(now.timestamp()),
        jti=jti,
    )

    token = jwt.encode(payload.model_dump(), SECRET_KEY, algorithm=ALGORITHM)
    return token, jti


def create_refresh_token(
    *,
    user_id: str,
    tenant_id: str,
    family_id: str,
    expires_delta: timedelta | None = None,
) -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS))
    jti = secrets.token_urlsafe(16)

    payload = RefreshTokenPayload(
        sub=user_id,
        tenant_id=tenant_id,
        family_id=family_id,
        type="refresh",
        exp=int(expire.timestamp()),
        iat=int(now.timestamp()),
        jti=jti,
    )

    token = jwt.encode(payload.model_dump(), SECRET_KEY, algorithm=ALGORITHM)
    return token, jti


def decode_token(token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"require": ["exp", "iat", "sub", "type", "jti"]},
        )
    except jwt.PyJWTError:
        return None


def verify_token_type(payload: dict[str, Any], expected_type: str) -> bool:
    return payload.get("type") == expected_type


def get_token_expiry(payload: dict[str, Any]) -> datetime | None:
    exp = payload.get("exp")
    if exp:
        return datetime.fromtimestamp(exp, tz=timezone.utc)
    return None


def is_token_expired(payload: dict[str, Any]) -> bool:
    exp = payload.get("exp")
    if not exp:
        return True
    return datetime.now(timezone.utc).timestamp() > exp


def create_token_family() -> str:
    return secrets.token_urlsafe(16)