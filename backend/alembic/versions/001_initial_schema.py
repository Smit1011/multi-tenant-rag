"""Initial schema with all 13 tables

Revision ID: 001
Revises: 
Create Date: 2026-11-05

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = "001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # tenants
    op.create_table(
        "tenants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False, unique=True),
        sa.Column("status", sa.Enum("active", "suspended", "deleted", name="tenant_status", create_constraint=False), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_tenants_status_deleted_at", "tenants", ["status", "deleted_at"])
    op.create_check_constraint("ck_tenants_slug_not_empty", "tenants", "length(slug) > 0")

    # users
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("full_name", sa.String(255), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_users_is_active_deleted_at", "users", ["is_active", "deleted_at"])
    op.create_check_constraint("ck_users_email_not_empty", "users", "length(email) > 0")

    # groups
    op.create_table(
        "groups",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint("uq_groups_tenant_name", "groups", ["tenant_id", "name"])
    op.create_index("ix_groups_tenant_deleted", "groups", ["tenant_id", "deleted_at"])
    op.create_check_constraint("ck_groups_name_not_empty", "groups", "length(name) > 0")

    # tenant_members
    op.create_table(
        "tenant_members",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.Enum("owner", "admin", "member", name="member_role", create_constraint=False), nullable=False, server_default="member"),
        sa.Column("clearance", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.Enum("active", "inactive", "pending", name="member_status", create_constraint=False), nullable=False, server_default="active"),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint("uq_tenant_members_tenant_user", "tenant_members", ["tenant_id", "user_id"])
    op.create_index("ix_tenant_members_tenant_status_deleted", "tenant_members", ["tenant_id", "status", "deleted_at"])
    op.create_check_constraint("ck_tenant_members_clearance_range", "tenant_members", "clearance >= 0 AND clearance <= 3")

    # group_members
    op.create_table(
        "group_members",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("group_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("groups.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_unique_constraint("uq_group_members_group_user", "group_members", ["group_id", "user_id"])
    op.create_index("ix_group_members_tenant_user", "group_members", ["tenant_id", "user_id"])

    # folders
    op.create_table(
        "folders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("folders.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("path", sa.String(1000), nullable=False),
        sa.Column("sensitivity", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_folders_tenant_parent_deleted", "folders", ["tenant_id", "parent_id", "deleted_at"])
    op.create_index("ix_folders_tenant_path", "folders", ["tenant_id", "path"])
    op.create_check_constraint("ck_folders_sensitivity_range", "folders", "sensitivity >= 0 AND sensitivity <= 3")
    op.create_check_constraint("ck_folders_name_not_empty", "folders", "length(name) > 0")
    op.create_check_constraint("ck_folders_path_not_empty", "folders", "length(path) > 0")

    # documents
    op.create_table(
        "documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("folder_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("folders.id", ondelete="SET NULL"), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("filename", sa.String(500), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_path", sa.String(1000), nullable=False),
        sa.Column("sensitivity", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("acl_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_documents_tenant_folder_status_deleted", "documents", ["tenant_id", "folder_id", "status", "deleted_at"])
    op.create_index("ix_documents_tenant_owner_deleted", "documents", ["tenant_id", "owner_id", "deleted_at"])
    op.create_index("ix_documents_sha256_tenant", "documents", ["sha256", "tenant_id"])
    op.create_check_constraint("ck_documents_sensitivity_range", "documents", "sensitivity >= 0 AND sensitivity <= 3")
    op.create_check_constraint("ck_documents_size_positive", "documents", "size_bytes > 0")
    op.create_check_constraint("ck_documents_title_not_empty", "documents", "length(title) > 0")
    op.create_check_constraint("ck_documents_acl_version_positive", "documents", "acl_version > 0")

    # document_acl
    op.create_table(
        "document_acl",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("principal_type", sa.String(10), nullable=False),
        sa.Column("principal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("permission", sa.String(10), nullable=False, server_default="allow"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_document_acl_doc_principal", "document_acl", ["document_id", "principal_type", "principal_id"])
    op.create_index("ix_document_acl_tenant_principal", "document_acl", ["tenant_id", "principal_type", "principal_id"])

    # chunks
    op.create_table(
        "chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("section", sa.String(500), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding", Vector(2560), nullable=False),
        sa.Column("allowed_roles", postgresql.ARRAY(sa.String(50)), nullable=False, server_default="{}"),
        sa.Column("allowed_groups", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False, server_default="{}"),
        sa.Column("allowed_users", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False, server_default="{}"),
        sa.Column("denied_users", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False, server_default="{}"),
        sa.Column("sensitivity", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("acl_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_chunks_tenant_document", "chunks", ["tenant_id", "document_id"])
    op.create_index("ix_chunks_tenant_chunk_index", "chunks", ["tenant_id", "document_id", "chunk_index"])
    # Vector index skipped: pgvector HNSW/IVFFlat limit is 2000 dims, we use 2560
    # Create manually after data exists: CREATE INDEX ... USING ivfflat ...
    op.execute("CREATE INDEX ix_chunks_allowed_roles_gin ON chunks USING gin (allowed_roles)")
    op.execute("CREATE INDEX ix_chunks_allowed_groups_gin ON chunks USING gin (allowed_groups)")
    op.execute("CREATE INDEX ix_chunks_allowed_users_gin ON chunks USING gin (allowed_users)")
    op.execute("CREATE INDEX ix_chunks_denied_users_gin ON chunks USING gin (denied_users)")
    op.create_check_constraint("ck_chunks_sensitivity_range", "chunks", "sensitivity >= 0 AND sensitivity <= 3")
    op.create_check_constraint("ck_chunks_chunk_index_nonneg", "chunks", "chunk_index >= 0")
    op.create_check_constraint("ck_chunks_acl_version_positive", "chunks", "acl_version > 0")

    # invites (references groups, so after groups)
    op.create_table(
        "invites",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("role", sa.String(50), nullable=False, server_default="member"),
        sa.Column("group_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("groups.id", ondelete="SET NULL"), nullable=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("max_uses", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_invites_tenant_status_expires", "invites", ["tenant_id", "status", "expires_at"])
    op.create_index("ix_invites_email_tenant", "invites", ["email", "tenant_id"])
    op.create_check_constraint("ck_invites_max_uses_positive", "invites", "max_uses > 0")
    op.create_check_constraint("ck_invites_used_count_range", "invites", "used_count >= 0 AND used_count <= max_uses")
    op.create_check_constraint("ck_invites_expires_after_created", "invites", "expires_at > created_at")

    # embedding_meta
    op.create_table(
        "embedding_meta",
        sa.Column("model", sa.String(100), primary_key=True),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("metric", sa.String(50), nullable=False, server_default="cosine"),
        sa.Column("precision", sa.String(50), nullable=False, server_default="float32"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
    )
    op.create_check_constraint("ck_embedding_meta_dimension_positive", "embedding_meta", "dimension > 0")

    # ingestion_jobs
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(2000), nullable=True),
        sa.Column("idempotency_key", sa.String(100), nullable=False, unique=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), onupdate=sa.func.now()),
    )
    op.create_index("ix_ingestion_jobs_tenant_status_lease", "ingestion_jobs", ["tenant_id", "status", "lease_expires_at"])
    op.create_index("ix_ingestion_jobs_document_status", "ingestion_jobs", ["document_id", "status"])
    op.create_check_constraint("ck_ingestion_jobs_attempts_nonneg", "ingestion_jobs", "attempts >= 0")
    op.create_check_constraint("ck_ingestion_jobs_max_attempts_positive", "ingestion_jobs", "max_attempts > 0")
    op.create_check_constraint("ck_ingestion_jobs_attempts_lte_max", "ingestion_jobs", "attempts <= max_attempts")

    # audit_log
    op.create_table(
        "audit_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ip", sa.String(45), nullable=True),
        sa.Column("metadata", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("prev_hash", sa.String(64), nullable=True),
        sa.Column("entry_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_audit_log_tenant_user_created", "audit_log", ["tenant_id", "user_id", "created_at"])
    op.create_index("ix_audit_log_tenant_event_created", "audit_log", ["tenant_id", "event_type", "created_at"])
    op.create_index("ix_audit_log_request_id", "audit_log", ["request_id"])
    op.create_check_constraint("ck_audit_log_entry_hash_length", "audit_log", "length(entry_hash) = 64")
    op.create_check_constraint("ck_audit_log_prev_hash_length", "audit_log", "prev_hash IS NULL OR length(prev_hash) = 64")

    # Insert default embedding_meta row
    op.execute(
        "INSERT INTO embedding_meta (model, dimension, metric, precision) "
        "VALUES ('Qwen3-Embedding-4B', 2560, 'cosine', 'float32') "
        "ON CONFLICT (model) DO NOTHING"
    )


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("ingestion_jobs")
    op.drop_table("embedding_meta")
    op.drop_table("invites")
    op.drop_table("chunks")
    op.drop_table("document_acl")
    op.drop_table("documents")
    op.drop_table("folders")
    op.drop_table("group_members")
    op.drop_table("groups")
    op.drop_table("tenant_members")
    op.drop_table("users")
    op.drop_table("tenants")

    # Enums are dropped automatically when tables using them are dropped
    op.execute("DROP TYPE IF EXISTS job_status")
    op.execute("DROP TYPE IF EXISTS acl_permission")
    op.execute("DROP TYPE IF EXISTS acl_principal_type")
    op.execute("DROP TYPE IF EXISTS document_status")
    op.execute("DROP TYPE IF EXISTS invite_status")
    op.execute("DROP TYPE IF EXISTS member_status")
    op.execute("DROP TYPE IF EXISTS member_role")
    op.execute("DROP TYPE IF EXISTS tenant_status")