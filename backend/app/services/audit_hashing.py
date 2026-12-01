
from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID


def build_audit_payload(
    *,
    tenant_id: UUID,
    user_id: UUID | None,
    event_type: str,
    request_id: UUID,
    ip: str | None,
    metadata: dict[str, Any] | None,
    prev_hash: str | None,
) -> dict[str, Any]:
    """Build the canonical payload used for audit hash generation."""
    return {
        "tenant_id": str(tenant_id),
        "user_id": str(user_id) if user_id else None,
        "event_type": event_type,
        "request_id": str(request_id),
        "ip": ip,
        "metadata": metadata,
        "prev_hash": prev_hash,
    }


def calculate_audit_hash(
    *,
    tenant_id: UUID,
    user_id: UUID | None,
    event_type: str,
    request_id: UUID,
    ip: str | None,
    metadata: dict[str, Any] | None,
    prev_hash: str | None,
) -> str:
    """Calculate the SHA-256 hash of the canonical audit payload."""
    payload = build_audit_payload(
        tenant_id=tenant_id,
        user_id=user_id,
        event_type=event_type,
        request_id=request_id,
        ip=ip,
        metadata=metadata,
        prev_hash=prev_hash,
    )

    canonical_payload = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )

    return hashlib.sha256(
        canonical_payload.encode("utf-8")
    ).hexdigest()
