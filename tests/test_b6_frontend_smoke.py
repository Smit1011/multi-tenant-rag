from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import jwt
import pytest

# Ensure repository root is importable when pytest runs from backend/
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from frontend.api_client import ApiClient, ApiError  # noqa: E402
from frontend.bulk_import import bulk_import_zip, parse_acl_map  # noqa: E402
from frontend.state import AUTH_KEY, get_role_flags, init_session  # noqa: E402


def _make_jwt(
    *,
    sub: str = "11111111-1111-1111-1111-111111111111",
    tenant_id: str = "22222222-2222-2222-2222-222222222222",
    roles: list[str] | None = None,
    exp_offset: int = 900,
) -> str:
    payload = {
        "sub": sub,
        "tenant_id": tenant_id,
        "roles": roles if roles is not None else ["member"],
        "exp": int(time.time()) + exp_offset,
    }
    return jwt.encode(payload, "test-secret-key-32-bytes-long!!!", algorithm="HS256")


class TestApiClientAndState:
    def test_login_and_role_flags(self):
        session: dict = {}
        access = _make_jwt(roles=["admin"])
        seen_paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(f"{request.method} {request.url.path}")
            if request.url.path == "/auth/login":
                return httpx.Response(
                    200,
                    json={
                        "access_token": access,
                        "refresh_token": "refresh-1",
                        "token_type": "bearer",
                        "expires_in": 900,
                    },
                )
            if request.url.path == "/auth/me":
                assert request.headers["Authorization"] == f"Bearer {access}"
                return httpx.Response(
                    200,
                    json={
                        "user_id": "11111111-1111-1111-1111-111111111111",
                        "email": "admin@example.com",
                        "is_active": True,
                        "tenant_id": "22222222-2222-2222-2222-222222222222",
                        "tenant_name": "Acme",
                        "tenant_slug": "acme",
                        "role": "admin",
                        "clearance": 2,
                        "groups": [],
                        "memberships": [],
                    },
                )
            return httpx.Response(404)

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        client.login("admin@example.com", "Password@123")

        assert "POST /auth/login" in seen_paths
        assert "GET /auth/me" in seen_paths
        flags = get_role_flags(session)
        assert flags.is_authenticated is True
        assert flags.is_tenant_admin is True
        assert flags.is_superadmin is False
        assert flags.is_member is False

    def test_superadmin_role_flags(self):
        session: dict = {}
        init_session(session)
        access = _make_jwt(
            tenant_id="00000000-0000-0000-0000-000000000000",
            roles=["superadmin"],
        )
        session[AUTH_KEY] = {
            "access_token": access,
            "refresh_token": "r-sa",
            "expires_at": time.time() + 900,
            "roles": ("superadmin",),
        }
        flags = get_role_flags(session)
        assert flags.is_superadmin is True
        assert flags.is_tenant_admin is False
        assert flags.is_member is False

    def test_concurrent_refresh_runs_once_under_lock(self):
        session: dict = {}
        init_session(session)
        expiring_access = _make_jwt(exp_offset=10)
        fresh_access = _make_jwt(exp_offset=900)
        session[AUTH_KEY] = {
            "access_token": expiring_access,
            "refresh_token": "refresh-old",
            "expires_at": time.time() + 10,
            "roles": ("member",),
        }

        refresh_calls = 0
        counter_lock = threading.Lock()

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal refresh_calls
            if request.url.path == "/auth/refresh":
                with counter_lock:
                    refresh_calls += 1
                    time.sleep(0.05)
                return httpx.Response(
                    200,
                    json={
                        "access_token": fresh_access,
                        "refresh_token": "refresh-new",
                        "token_type": "bearer",
                        "expires_in": 900,
                    },
                )
            if request.url.path == "/documents":
                assert request.headers["Authorization"] == f"Bearer {fresh_access}"
                return httpx.Response(200, json={"documents": [], "total": 0})
            return httpx.Response(404)

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: client.list_documents(), range(4)))

        assert len(results) == 4
        assert refresh_calls == 1
        assert session[AUTH_KEY]["refresh_token"] == "refresh-new"

    def test_401_triggers_single_refresh_retry_and_clears_on_failure(self):
        session: dict = {}
        init_session(session)
        session[AUTH_KEY] = {
            "access_token": _make_jwt(exp_offset=900),
            "refresh_token": "refresh-revoked",
            "expires_at": time.time() + 900,
            "roles": ("member",),
        }

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/documents":
                return httpx.Response(401, json={"detail": "Token expired"})
            if request.url.path == "/auth/refresh":
                return httpx.Response(401, json={"detail": "Refresh token revoked"})
            return httpx.Response(500)

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        with pytest.raises(ApiError) as exc_info:
            client.list_documents()

        assert exc_info.value.status_code == 401
        assert AUTH_KEY not in session

    def test_switch_tenant_clears_tenant_scoped_state(self):
        session: dict = {
            "chat_messages": [{"role": "user", "content": "secret tenant A"}],
            "conversation_id": "conv-a",
            "selected_doc_id": "doc-a",
            "selected_folder_id": "folder-a",
            "doc_page": 3,
            "last_audit_verify": {"valid": True},
        }
        init_session(session)
        session[AUTH_KEY] = {
            "access_token": _make_jwt(tenant_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
            "refresh_token": "refresh-a",
            "expires_at": time.time() + 900,
            "roles": ("member",),
        }

        new_access = _make_jwt(tenant_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/switch-tenant":
                return httpx.Response(
                    200,
                    json={
                        "access_token": new_access,
                        "refresh_token": "refresh-b",
                        "token_type": "bearer",
                        "expires_in": 900,
                    },
                )
            if request.url.path == "/auth/me":
                return httpx.Response(
                    200,
                    json={
                        "user_id": "11111111-1111-1111-1111-111111111111",
                        "email": "user@example.com",
                        "is_active": True,
                        "tenant_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                        "tenant_name": "Tenant B",
                        "tenant_slug": "tenant-b",
                        "role": "member",
                        "clearance": 1,
                        "groups": [],
                        "memberships": [],
                    },
                )
            return httpx.Response(404)

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        client.switch_tenant("tenant-b")

        assert session["chat_messages"] == []
        assert "conversation_id" not in session
        assert "selected_doc_id" not in session
        assert "selected_folder_id" not in session
        assert "doc_page" not in session
        assert "last_audit_verify" not in session
        assert session["me"]["tenant_slug"] == "tenant-b"

    def test_upload_sends_folder_id_as_query_param_and_audit_verify_uses_get(self):
        session: dict = {}
        init_session(session)
        session[AUTH_KEY] = {
            "access_token": _make_jwt(roles=["admin"]),
            "refresh_token": "refresh-1",
            "expires_at": time.time() + 900,
            "roles": ("admin",),
        }

        captured: list[tuple[str, str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append((request.method, request.url.path, request.url.query.decode()))
            if request.url.path == "/documents":
                return httpx.Response(
                    201,
                    json={"id": "doc-1", "filename": "a.txt", "status": "pending"},
                )
            if request.url.path == "/audit/verify":
                return httpx.Response(200, json={"valid": True, "verified_count": 5})
            return httpx.Response(403, json={"detail": "Forbidden"})

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        client.upload_document(b"hello", "a.txt", "text/plain", folder_id="folder-123")
        verify_res = client.verify_audit_chain()

        assert ("POST", "/documents", "folder_id=folder-123") in captured
        assert ("GET", "/audit/verify", "") in captured
        assert verify_res["valid"] is True

    def test_change_password_clears_session_and_handles_http_errors(self):
        session: dict = {}
        init_session(session)
        session[AUTH_KEY] = {
            "access_token": _make_jwt(roles=["member"]),
            "refresh_token": "refresh-1",
            "expires_at": time.time() + 900,
            "roles": ("member",),
        }

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/password/change":
                return httpx.Response(200, json={"detail": "Password changed successfully"})
            if request.url.path == "/platform/tenants":
                return httpx.Response(403, json={"detail": "Superadmin access required"})
            return httpx.Response(500)

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        with pytest.raises(ApiError) as exc_403:
            client.list_platform_tenants()
        assert exc_403.value.status_code == 403

        client.change_password("OldPass@123", "NewPass@123")
        assert AUTH_KEY not in session

    def test_bulk_import_zip_creates_departments_and_option_b_acls(self):
        session: dict = {}
        init_session(session)
        session[AUTH_KEY] = {
            "access_token": _make_jwt(roles=["owner"]),
            "refresh_token": "refresh-1",
            "expires_at": time.time() + 900,
            "roles": ("owner",),
        }

        acl_raw = json.dumps(
            {
                "marketing/devsecops2.md": {"sensitivity": 3},
                "hr_people/onboarding-buddies.md": {"sensitivity": 0},
            }
        ).encode("utf-8")
        acl_map = parse_acl_map(acl_raw)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("root_folder/marketing/devsecops2.md", b"# Secret")
            zf.writestr("hr_people/onboarding-buddies.md", b"# Public")

        created_folders: list[str] = []
        created_depts: list[str] = []
        updated_sensitivities: list[tuple[str, int]] = []
        acls_put: list[tuple[str, str, str, str]] = []
        doc_counter = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal doc_counter
            if request.method == "POST" and request.url.path == "/folders":
                body = json.loads(request.content)
                created_folders.append(body["name"])
                return httpx.Response(
                    201,
                    json={"id": f"folder-{body['name']}", "name": body["name"], "sensitivity": 0},
                )
            if request.method == "POST" and request.url.path == "/groups":
                body = json.loads(request.content)
                created_depts.append(body["name"])
                return httpx.Response(
                    201,
                    json={"id": f"dept-{body['name']}", "name": body["name"]},
                )
            if request.method == "POST" and request.url.path == "/documents":
                doc_counter += 1
                return httpx.Response(
                    201,
                    json={
                        "id": f"doc-{doc_counter}",
                        "filename": "f.md",
                        "sensitivity": 0,
                        "status": "pending",
                    },
                )
            if request.method == "PATCH" and request.url.path.startswith("/documents/"):
                body = json.loads(request.content)
                updated_sensitivities.append((request.url.path, body["sensitivity"]))
                return httpx.Response(200, json={"id": "doc-1", "sensitivity": body["sensitivity"]})
            if request.method == "PUT" and request.url.path.endswith("/acl"):
                body = json.loads(request.content)
                acls_put.append(
                    (
                        request.url.path,
                        body["principal_type"],
                        body["principal_id"],
                        body["permission"],
                    )
                )
                return httpx.Response(200, json={"id": "acl-1"})
            return httpx.Response(404)

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        res = bulk_import_zip(
            client,
            buf.getvalue(),
            acl_map,
            existing_folders=[],
            existing_groups=[],
        )

        assert res.uploaded == 2
        assert res.failed == 0
        assert res.folders_created == 2
        assert res.departments_created == 2
        assert created_folders == ["marketing", "hr_people"]
        assert created_depts == ["marketing", "hr_people"]
        assert updated_sensitivities == [("/documents/doc-1", 3)]
        # Option B: doc-1 (L3 marketing) -> marketing only; doc-2 (L0) -> all departments
        assert ("/documents/doc-1/acl", "group", "dept-marketing", "allow") in acls_put
        assert ("/documents/doc-1/acl", "group", "dept-hr_people", "allow") not in acls_put
        assert ("/documents/doc-2/acl", "group", "dept-marketing", "allow") in acls_put
        assert ("/documents/doc-2/acl", "group", "dept-hr_people", "allow") in acls_put

    def test_create_invite_sends_department_group_id(self):
        session: dict = {}
        init_session(session)
        session[AUTH_KEY] = {
            "access_token": _make_jwt(roles=["owner"]),
            "refresh_token": "refresh-1",
            "expires_at": time.time() + 900,
            "roles": ("owner",),
        }
        sent_bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path == "/tenants/t-1/invites":
                sent_bodies.append(json.loads(request.content))
                return httpx.Response(201, json={"id": "inv-1"})
            return httpx.Response(404)

        client = ApiClient(session, transport=httpx.MockTransport(handler))
        client.create_invite("t-1", email="m@example.com", role="member", group_id="dept-marketing")
        assert sent_bodies == [
            {
                "email": "m@example.com",
                "role": "member",
                "group_id": "dept-marketing",
                "max_uses": 1,
                "expires_in_hours": 72,
            }
        ]


@pytest.mark.skipif(os.getenv("RUN_E2E") != "1", reason="Set RUN_E2E=1 to run live API smoke tests")
class TestLiveApiSmoke:
    def test_health_and_admin_login_query_smoke(self):
        base_url = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
        health = httpx.get(f"{base_url}/health", timeout=10.0)
        assert health.status_code == 200

        email = os.environ["E2E_ADMIN_EMAIL"]
        password = os.environ["E2E_ADMIN_PASSWORD"]
        session: dict = {}
        client = ApiClient(session, base_url=base_url)
        client.login(email, password)

        query_resp = client.query("What documents are available?")
        assert "answer" in query_resp
        assert "citations" in query_resp
        assert "request_id" in query_resp

        client.logout()
        assert AUTH_KEY not in session
