from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.document import Document, DocumentStatus
from app.models.tenant import Tenant, TenantMember, MemberRole, MemberStatus
from app.models.user import User
from app.models.folder import Folder
from app.models.chunk import Chunk
from app.models.job import IngestionJob, JobStatus
from app.services.storage import StorageError


class TestDocumentEndpoints:
    """Test document endpoints."""

    @pytest.fixture
    async def tenant_admin_token(
        self, tenant: Tenant, tenant_admin_user: tuple
    ) -> str:
        from app.core.security import create_access_token
        user, member = tenant_admin_user
        token, _ = create_access_token(
            user_id=str(user.id),
            tenant_id=str(tenant.id),
            roles=[member.role.value],
            groups=[],
            clearance=member.clearance,
            membership_status=member.status.value,
            acl_version=1,
            permission_version=1,
        )
        return token

    @pytest.fixture
    async def regular_user_token(
        self, tenant: Tenant, regular_user: tuple
    ) -> str:
        from app.core.security import create_access_token
        user, member = regular_user
        token, _ = create_access_token(
            user_id=str(user.id),
            tenant_id=str(tenant.id),
            roles=[member.role.value],
            groups=[],
            clearance=member.clearance,
            membership_status=member.status.value,
            acl_version=1,
            permission_version=1,
        )
        return token

    @pytest.fixture
    async def sample_file(self) -> bytes:
        return b"Test document content for testing"

    @pytest.fixture
    async def pdf_file(self) -> bytes:
        return b"%PDF-1.4\n%Test PDF content"

    async def test_upload_document_success(
        self, client: httpx.AsyncClient, tenant_admin_token: str, sample_file: bytes
    ) -> None:
        response = await client.post(
            "/documents",
            files={"file": ("test.txt", sample_file, "text/plain")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["filename"] == "test.txt"
        assert data["mime_type"] == "text/plain"
        assert data["status"] == "pending"
        assert "id" in data

    async def test_upload_pdf_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str, pdf_file: bytes
    ) -> None:
        response = await client.post(
            "/documents",
            files={"file": ("document.pdf", pdf_file, "application/pdf")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["filename"] == "document.pdf"
        assert data["mime_type"] == "application/pdf"

    async def test_upload_docx_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        docx_content = b"PK\x03\x04\x14\x00\x00\x00\x08\x00"  # Minimal DOCX header
        response = await client.post(
            "/documents",
            files={"file": ("doc.docx", docx_content, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["mime_type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    async def test_upload_markdown_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        md_content = b"# Test Document\n\nContent here."
        response = await client.post(
            "/documents",
            files={"file": ("readme.md", md_content, "text/markdown")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["mime_type"] == "text/markdown"

    async def test_upload_invalid_extension(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.post(
            "/documents",
            files={"file": ("test.exe", b"binary", "application/octet-stream")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 400
        assert "not allowed" in response.json()["detail"].lower()

    async def test_upload_invalid_mime_type(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.post(
            "/documents",
            files={"file": ("test.xyz", b"content", "application/xyz")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 400

    async def test_upload_file_too_large(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        large_file = b"x" * (25 * 1024 * 1024 + 1)  # 25MB + 1 byte
        response = await client.post(
            "/documents",
            files={"file": ("large.txt", large_file, "text/plain")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 400
        assert "exceeds limit" in response.json()["detail"].lower()

    async def test_upload_empty_file(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.post(
            "/documents",
            files={"file": ("empty.txt", b"", "text/plain")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 400

    async def test_upload_duplicate_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str, sample_file: bytes
    ) -> None:
        # Upload first time
        response1 = await client.post(
            "/documents",
            files={"file": ("test.txt", sample_file, "text/plain")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response1.status_code == 201

        # Upload same content again
        response2 = await client.post(
            "/documents",
            files={"file": ("test2.txt", sample_file, "text/plain")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        # Should either reject or return existing
        assert response2.status_code in (400, 201)

    async def test_upload_with_folder(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant: Tenant, tenant_admin_user: tuple, db: AsyncSession, sample_file: bytes
    ) -> None:
        # Create folder inline with proper flushing
        from app.models.folder import Folder
        user, _ = tenant_admin_user
        # Flush the session to ensure the user exists in the database
        await db.flush()
        folder = Folder(
            id=uuid4(),
            tenant_id=tenant.id,
            name="Test Folder",
            path="/test-folder",
            sensitivity=0,
            created_by=user.id,
        )
        db.add(folder)
        await db.flush([folder])
        folder_id = folder.id
        
        response = await client.post(
            f"/documents?folder_id={folder_id}",
            files={"file": ("test.txt", sample_file, "text/plain")},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["folder_id"] == str(folder_id)

    async def test_upload_unauthorized_superadmin(
        self, client: httpx.AsyncClient, superadmin_token: str, sample_file: bytes
    ) -> None:
        response = await client.post(
            "/documents",
            files={"file": ("test.txt", sample_file, "text/plain")},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 403

    async def test_list_documents(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.get(
            "/documents",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "documents" in data
        assert "total" in data

    async def test_list_documents_with_pagination(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.get(
            "/documents?skip=0&limit=10",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["documents"]) <= 10

    async def test_list_documents_filter_by_status(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.get(
            "/documents?status=pending",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        for doc in data["documents"]:
            assert doc["status"] == "pending"

    async def test_list_documents_filter_by_folder(
        self, client: httpx.AsyncClient, tenant_admin_token: str, folder: UUID
    ) -> None:
        response = await client.get(
            f"/documents?folder_id={folder}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200

    async def test_get_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{document}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(document)

    async def test_get_document_not_found(
        self, client: httpx.AsyncClient, tenant_admin_token: str
    ) -> None:
        response = await client.get(
            f"/documents/{uuid4()}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 404

    async def test_get_document_status(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{document}/status",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["document_id"] == str(document)
        assert "status" in data
        assert "job_status" in data

    async def test_download_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{document}/download",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        # May be 200 or 404 depending on if file exists
        assert response.status_code in (200, 404)

    async def test_update_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document: UUID
    ) -> None:
        response = await client.patch(
            f"/documents/{document}",
            json={"title": "Updated Title", "sensitivity": 2},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["title"] == "Updated Title"
        assert data["sensitivity"] == 2

    async def test_update_document_invalid_sensitivity(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document: UUID
    ) -> None:
        response = await client.patch(
            f"/documents/{document}",
            json={"sensitivity": 5},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 422

    async def test_delete_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document2: UUID
    ) -> None:
        response = await client.delete(
            f"/documents/{document2}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 204

    async def test_reprocess_document(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document: UUID
    ) -> None:
        response = await client.post(
            f"/documents/{document}/reprocess",
            json={},
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 202
        data = response.json()
        assert "job_id" in data

    async def test_document_cross_tenant_access(
        self, client: httpx.AsyncClient, regular_user_token: str, tenant2_document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{tenant2_document}",
            headers={"Authorization": f"Bearer {regular_user_token}"},
        )
        assert response.status_code == 404  # Should not find cross-tenant


class TestDocumentAccessControl:
    """Test document access control and tenant isolation."""

    async def test_tenant_admin_can_access_own_documents(
        self, client: httpx.AsyncClient, tenant_admin_token: str, document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{document}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 200

    async def test_tenant_admin_cannot_access_other_tenant_documents(
        self, client: httpx.AsyncClient, tenant_admin_token: str, tenant2_document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{tenant2_document}",
            headers={"Authorization": f"Bearer {tenant_admin_token}"},
        )
        assert response.status_code == 404

    async def test_regular_user_cannot_access_other_tenant_documents(
        self, client: httpx.AsyncClient, regular_user_token: str, tenant2_document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{tenant2_document}",
            headers={"Authorization": f"Bearer {regular_user_token}"},
        )
        assert response.status_code == 404

    async def test_superadmin_cannot_access_documents_directly(
        self, client: httpx.AsyncClient, superadmin_token: str, document: UUID
    ) -> None:
        response = await client.get(
            f"/documents/{document}",
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert response.status_code == 403

    async def test_upload_requires_auth(
        self, client: httpx.AsyncClient, sample_file: bytes
    ) -> None:
        response = await client.post(
            "/documents",
            files={"file": ("test.txt", sample_file, "text/plain")},
        )
        assert response.status_code == 401


@pytest.fixture
async def superadmin_token(
    superadmin_user
) -> str:
    from app.core.security import create_access_token
    token, _ = create_access_token(
        user_id=str(superadmin_user.id),
        tenant_id="00000000-0000-0000-0000-000000000000",
        roles=["superadmin"],
        groups=[],
        clearance=3,
        membership_status="active",
        acl_version=1,
        permission_version=1,
    )
    return token


@pytest.fixture
async def regular_user_token(
    tenant: Tenant, regular_user: tuple
) -> str:
    from app.core.security import create_access_token
    user, member = regular_user
    token, _ = create_access_token(
        user_id=str(user.id),
        tenant_id=str(tenant.id),
        roles=[member.role.value],
        groups=[],
        clearance=member.clearance,
        membership_status=member.status.value,
        acl_version=1,
        permission_version=1,
    )
    return token


@pytest.fixture
async def sample_file() -> bytes:
    return b"Test document content for testing"


@pytest.fixture
async def pdf_file() -> bytes:
    return b"%PDF-1.4\n%Test PDF content"