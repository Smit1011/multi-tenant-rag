from __future__ import annotations

from app.schemas.auth import *
from app.schemas.document import *
from app.schemas.invite import *
from app.schemas.group import *
from app.schemas.folder import *
from app.schemas.tenant_membership import *
from app.schemas.document_acl import *
from app.schemas.audit import *
from app.schemas.rag import *
from app.schemas.platform import *

__all__ = [
    # auth
    "LoginRequest",
    "RegisterTenantRequest",
    "SwitchTenantRequest",
    "TokenResponse",
    "RefreshRequest",
    "InviteCreateRequest",
    "InviteAcceptRequest",
    "InvitePreviewResponse",
    "InviteResponse",
    "InviteListResponse",
    "MeResponse",
    "TenantMembershipResponse",
    "PasswordResetRequest",
    "PasswordResetConfirmRequest",
    "ChangePasswordRequest",
    # document
    "DocumentCreateRequest",
    "DocumentResponse",
    "DocumentListResponse",
    "DocumentStatusResponse",
    "DocumentUpdateRequest",
    "DocumentReprocessRequest",
    # invite
    "InviteCreateRequest",
    "InviteAcceptRequest",
    "InvitePreviewResponse",
    "InviteResponse",
    "InviteListResponse",
    "InviteRevokeRequest",
    # group
    "GroupCreateRequest",
    "GroupUpdateRequest",
    "GroupResponse",
    "GroupListResponse",
    "GroupMemberCreateRequest",
    "GroupMemberResponse",
    "GroupMemberListResponse",
    # folder
    "FolderCreateRequest",
    "FolderUpdateRequest",
    "FolderResponse",
    "FolderListResponse",
    # tenant membership
    "TenantMemberUpdateRequest",
    "TenantMemberResponse",
    "TenantMemberListResponse",
    # document acl
    "DocumentACLCreateRequest",
    "DocumentACLUpdateRequest",
    "DocumentACLResponse",
    "DocumentACLListResponse",
    # audit
    "AuditLogResponse",
    "AuditLogListResponse",
    "AuditVerifyResponse",
    "AuditAlertResponse",
    "AuditAlertListResponse",
    # rag
    "RagQueryRequest",
    "RagCitation",
    "RagQueryResponse",
    "RagStreamChunk",
    # platform
    "PlatformTenantCreateRequest",
    "PlatformTenantResponse",
    "PlatformTenantListResponse",
    "PlatformStatsResponse",
]