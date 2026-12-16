from __future__ import annotations

from app.api.v1 import (
    audit,
    auth,
    conversations,
    document_acl,
    documents,
    folders,
    group_members,
    groups,
    invites,
    platform,
    platform_stats,
    query,
    tenants,
)

__all__ = [
    "auth",
    "invites",
    "platform",
    "documents",
    "tenants",
    "groups",
    "group_members",
    "folders",
    "document_acl",
    "query",
    "conversations",
    "audit",
    "platform_stats",
]