from __future__ import annotations

import threading
import time
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import httpx

from frontend.config import config
from frontend.state import (
    AUTH_KEY,
    ME_KEY,
    REFRESH_LOCK_KEY,
    clear_auth_session,
    clear_tenant_scoped_state,
    init_session,
    set_auth_tokens,
)


class ApiError(Exception):
    """Structured HTTP / transport error surfaced to Streamlit views."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"[{status_code}] {detail}")


class ApiClient:
    """Thread-safe FastAPI client managing JWT access & rotating refresh tokens."""

    def __init__(
        self,
        session: MutableMapping[str, Any],
        base_url: str = config.api_base_url,
        timeout: float = config.request_timeout_seconds,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        init_session(session)
        self.session = session
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self._shared_client: httpx.Client | None = None

    def _build_client(
        self,
        timeout: float | None = None,
        limits: httpx.Limits | None = None,
    ) -> httpx.Client:
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "timeout": timeout or self.timeout,
        }
        if limits is not None:
            kwargs["limits"] = limits
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    @contextmanager
    def pooled(self) -> Iterator[ApiClient]:
        """Reuse a single httpx.Client connection pool across multiple requests."""
        if self._shared_client is not None:
            yield self
            return
        client = self._build_client(
            limits=httpx.Limits(max_connections=12, max_keepalive_connections=6)
        )
        self._shared_client = client
        try:
            yield self
        finally:
            self._shared_client = None
            client.close()

    @staticmethod
    def _extract_detail(response: httpx.Response) -> str:
        try:
            data = response.json()
            if isinstance(data, dict):
                detail = data.get("detail")
                if isinstance(detail, str):
                    return detail
                if isinstance(detail, (list, dict)):
                    return str(detail)
            return response.text or f"HTTP {response.status_code}"
        except Exception:
            return response.text or f"HTTP {response.status_code}"

    def _refresh_tokens_locked(self, force: bool = False) -> None:
        """Refresh tokens under a per-session lock to prevent concurrent reuse detection."""
        lock: threading.Lock = self.session[REFRESH_LOCK_KEY]
        with lock:
            auth = self.session.get(AUTH_KEY)
            if not auth or not auth.get("refresh_token"):
                clear_auth_session(self.session)
                raise ApiError(401, "Session expired. Please log in again.")

            if not force and float(auth.get("expires_at", 0)) - time.time() > 60:
                return

            try:
                with self._build_client() as client:
                    resp = client.post(
                        "/auth/refresh",
                        json={"refresh_token": auth["refresh_token"]},
                    )
            except httpx.TimeoutException as exc:
                raise ApiError(504, "Authentication refresh timed out. Please retry.") from exc
            except httpx.RequestError as exc:
                raise ApiError(503, f"Backend unavailable during token refresh: {exc}") from exc

            if resp.status_code in (400, 401, 403):
                clear_auth_session(self.session)
                raise ApiError(401, "Session expired or revoked. Please log in again.")
            if resp.status_code >= 400:
                raise ApiError(resp.status_code, self._extract_detail(resp))

            set_auth_tokens(self.session, resp.json())

    def _ensure_valid_access_token(self) -> str:
        auth = self.session.get(AUTH_KEY)
        if not auth or not auth.get("access_token"):
            raise ApiError(401, "Authentication required.")
        if float(auth.get("expires_at", 0)) - time.time() <= 60:
            self._refresh_tokens_locked(force=False)
            auth = self.session.get(AUTH_KEY) or {}
        return str(auth["access_token"])

    def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        retry_on_401: bool = True,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}) or {})
        if auth:
            token = self._ensure_valid_access_token()
            headers["Authorization"] = f"Bearer {token}"

        try:
            if self._shared_client is not None:
                resp = self._shared_client.request(
                    method,
                    path,
                    headers=headers,
                    timeout=timeout or self.timeout,
                    **kwargs,
                )
            else:
                with self._build_client(timeout=timeout) as client:
                    resp = client.request(method, path, headers=headers, **kwargs)
        except httpx.TimeoutException as exc:
            raise ApiError(504, "Request timed out. The backend may be busy.") from exc
        except httpx.RequestError as exc:
            raise ApiError(503, f"Cannot reach backend API at {self.base_url}: {exc}") from exc

        if resp.status_code == 401 and auth and retry_on_401:
            self._refresh_tokens_locked(force=True)
            return self._request(
                method,
                path,
                auth=True,
                retry_on_401=False,
                timeout=timeout,
                headers={k: v for k, v in headers.items() if k.lower() != "authorization"},
                **kwargs,
            )

        if resp.status_code >= 400:
            if resp.status_code == 401 and auth:
                clear_auth_session(self.session)
            raise ApiError(resp.status_code, self._extract_detail(resp))

        return resp

    # ── Auth & Session ──────────────────────────────────────────────────

    def login(self, email: str, password: str, tenant_slug: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"email": email, "password": password}
        if tenant_slug and tenant_slug.strip():
            payload["tenant_slug"] = tenant_slug.strip()
        resp = self._request("POST", "/auth/login", auth=False, json=payload)
        token_data = resp.json()
        clear_tenant_scoped_state(self.session)
        set_auth_tokens(self.session, token_data)
        self.get_me()
        return token_data

    def logout(self, all_devices: bool = False) -> None:
        auth = self.session.get(AUTH_KEY) or {}
        refresh_token = auth.get("refresh_token")
        try:
            if auth.get("access_token"):
                self._request(
                    "POST",
                    "/auth/logout",
                    retry_on_401=False,
                    json={"refresh_token": refresh_token, "all_devices": all_devices},
                )
        finally:
            clear_auth_session(self.session)

    def create_session_ticket(self) -> str | None:
        auth = self.session.get(AUTH_KEY) or {}
        refresh_token = auth.get("refresh_token")
        if not refresh_token or not auth.get("access_token"):
            return None
        resp = self._request(
            "POST",
            "/auth/session-ticket",
            json={"refresh_token": str(refresh_token)},
        )
        return str(resp.json()["ticket"])

    def restore_session_from_refresh_token(self, refresh_token: str) -> bool:
        if not refresh_token or not refresh_token.strip():
            return False
        self.session[AUTH_KEY] = {
            "access_token": "",
            "refresh_token": refresh_token.strip(),
            "expires_at": 0,
            "roles": (),
            "tenant_id": None,
            "user_id": None,
        }
        try:
            self._refresh_tokens_locked(force=True)
            self.get_me()
            return True
        except ApiError:
            clear_auth_session(self.session)
            return False

    def switch_tenant(self, tenant_slug: str) -> dict[str, Any]:
        auth = self.session.get(AUTH_KEY) or {}
        resp = self._request(
            "POST",
            "/auth/switch-tenant",
            json={"tenant_slug": tenant_slug, "refresh_token": auth.get("refresh_token")},
        )
        token_data = resp.json()
        clear_tenant_scoped_state(self.session)
        set_auth_tokens(self.session, token_data)
        self.get_me()
        return token_data

    def get_me(self) -> dict[str, Any]:
        resp = self._request("GET", "/auth/me")
        me = resp.json()
        self.session[ME_KEY] = me
        return me

    def forgot_password(self, email: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/auth/password/forgot",
            auth=False,
            json={"email": email},
        ).json()

    def reset_password(self, token: str, password: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/auth/password/reset",
            auth=False,
            json={"token": token, "password": password},
        ).json()

    def change_password(self, current_password: str, new_password: str) -> dict[str, Any]:
        data = self._request(
            "POST",
            "/auth/password/change",
            json={"current_password": current_password, "new_password": new_password},
        ).json()
        # Backend revokes all user refresh tokens on password change; require fresh login.
        clear_auth_session(self.session)
        return data

    def list_sessions(self) -> list[dict[str, Any]]:
        return self._request("GET", "/auth/sessions").json()

    # ── Public Invites ──────────────────────────────────────────────────

    def preview_invite(self, token: str) -> dict[str, Any]:
        return self._request("GET", f"/tenants/auth/invites/{token}", auth=False).json()

    def accept_invite(self, token: str, password: str, full_name: str) -> dict[str, Any]:
        token_data = self._request(
            "POST",
            "/tenants/auth/invites/accept",
            auth=False,
            json={"token": token, "password": password, "full_name": full_name},
        ).json()
        clear_tenant_scoped_state(self.session)
        set_auth_tokens(self.session, token_data)
        self.get_me()
        return token_data

    # ── Documents & Folders ─────────────────────────────────────────────

    def list_documents(
        self,
        *,
        skip: int = 0,
        limit: int = 50,
        folder_id: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"skip": skip, "limit": limit}
        if folder_id:
            params["folder_id"] = folder_id
        if status and status != "all":
            params["status"] = status
        return self._request("GET", "/documents", params=params).json()

    def get_document(self, document_id: str | UUID) -> dict[str, Any]:
        return self._request("GET", f"/documents/{document_id}").json()

    def get_document_status(self, document_id: str | UUID) -> dict[str, Any]:
        return self._request("GET", f"/documents/{document_id}/status").json()

    def upload_document(
        self,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
        folder_id: str | None = None,
    ) -> dict[str, Any]:
        # Backend expects folder_id as a query parameter (documents.py:61).
        params = {"folder_id": folder_id} if folder_id else None
        files = {"file": (filename, file_bytes, mime_type or "application/octet-stream")}
        return self._request(
            "POST",
            "/documents",
            params=params,
            files=files,
            timeout=config.query_timeout_seconds,
        ).json()

    def update_document(
        self,
        document_id: str | UUID,
        *,
        title: str | None = None,
        folder_id: str | None = None,
        sensitivity: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if title is not None:
            payload["title"] = title
        if folder_id is not None:
            payload["folder_id"] = folder_id or None
        if sensitivity is not None:
            payload["sensitivity"] = sensitivity
        return self._request("PATCH", f"/documents/{document_id}", json=payload).json()

    def delete_document(self, document_id: str | UUID) -> None:
        self._request("DELETE", f"/documents/{document_id}")

    def reprocess_document(self, document_id: str | UUID) -> dict[str, Any]:
        return self._request("POST", f"/documents/{document_id}/reprocess", json={}).json()

    def upload_dataset_zip(
        self,
        zip_bytes: bytes,
        zip_name: str,
        acl_bytes: bytes,
        acl_name: str = "acl_map.json",
    ) -> dict[str, Any]:
        files = {
            "zip_file": (zip_name, zip_bytes, "application/zip"),
            "acl_map_file": (acl_name, acl_bytes, "application/json"),
        }
        return self._request(
            "POST",
            "/documents/datasets/upload",
            files=files,
            timeout=config.query_timeout_seconds,
        ).json()

    def run_ingestion_batch(self, batch_id: str | UUID) -> dict[str, Any]:
        return self._request("POST", f"/documents/batches/{batch_id}/run").json()

    def get_batch_status(self, batch_id: str | UUID) -> dict[str, Any]:
        return self._request("GET", f"/documents/batches/{batch_id}/status").json()

    def download_document(self, document_id: str | UUID) -> tuple[bytes, str]:
        resp = self._request(
            "GET",
            f"/documents/{document_id}/download",
            timeout=config.query_timeout_seconds,
        )
        disposition = resp.headers.get("Content-Disposition", "")
        filename = f"document_{document_id}"
        if 'filename="' in disposition:
            filename = disposition.split('filename="', 1)[1].split('"', 1)[0]
        return resp.content, filename

    def list_folders(self, *, skip: int = 0, limit: int = 100) -> dict[str, Any]:
        return self._request("GET", "/folders", params={"skip": skip, "limit": limit}).json()

    def create_folder(
        self,
        name: str,
        *,
        parent_id: str | None = None,
        sensitivity: int = 0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name, "sensitivity": sensitivity}
        if parent_id:
            payload["parent_id"] = parent_id
        return self._request("POST", "/folders", json=payload).json()

    def update_folder(
        self,
        folder_id: str | UUID,
        *,
        name: str | None = None,
        sensitivity: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if name is not None:
            payload["name"] = name
        if sensitivity is not None:
            payload["sensitivity"] = sensitivity
        return self._request("PATCH", f"/folders/{folder_id}", json=payload).json()

    def delete_folder(self, folder_id: str | UUID) -> None:
        self._request("DELETE", f"/folders/{folder_id}")

    # ── Document ACLs ───────────────────────────────────────────────────

    def list_document_acl(self, document_id: str | UUID) -> dict[str, Any]:
        return self._request("GET", f"/documents/{document_id}/acl").json()

    def upsert_document_acl(
        self,
        document_id: str | UUID,
        principal_type: str,
        principal_id: str,
        permission: str,
    ) -> dict[str, Any]:
        return self._request(
            "PUT",
            f"/documents/{document_id}/acl",
            json={
                "principal_type": principal_type,
                "principal_id": principal_id,
                "permission": permission,
            },
        ).json()

    def delete_document_acl(
        self,
        document_id: str | UUID,
        principal_type: str,
        principal_id: str,
    ) -> None:
        self._request("DELETE", f"/documents/{document_id}/acl/{principal_type}/{principal_id}")

    # ── RAG Query ───────────────────────────────────────────────────────

    def query(
        self,
        question: str,
        *,
        conversation_id: str | None = None,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"question": question}
        if conversation_id:
            payload["conversation_id"] = conversation_id
        if filters:
            payload["filters"] = filters
        return self._request(
            "POST",
            "/query",
            json=payload,
            timeout=config.query_timeout_seconds,
        ).json()

    def list_conversations(self, skip: int = 0, limit: int = 30) -> dict[str, Any]:
        return self._request(
            "GET",
            "/conversations",
            params={"skip": skip, "limit": limit},
        ).json()

    def get_conversation_messages(self, conversation_id: str | UUID) -> dict[str, Any]:
        return self._request("GET", f"/conversations/{conversation_id}/messages").json()

    def delete_conversation(self, conversation_id: str | UUID) -> None:
        self._request("DELETE", f"/conversations/{conversation_id}")

    # ── Tenant Admin (Members, Groups, Invites, Audit) ──────────────────

    def get_current_tenant(self) -> dict[str, Any]:
        return self._request("GET", "/tenants/current").json()

    def list_members(self, *, skip: int = 0, limit: int = 50) -> dict[str, Any]:
        return self._request(
            "GET",
            "/tenants/current/members",
            params={"skip": skip, "limit": limit},
        ).json()

    def update_member(
        self,
        user_id: str,
        *,
        role: str | None = None,
        clearance: int | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if role is not None:
            payload["role"] = role
        if clearance is not None:
            payload["clearance"] = clearance
        if status is not None:
            payload["status"] = status
        return self._request("PATCH", f"/tenants/current/members/{user_id}", json=payload).json()

    def remove_member(self, user_id: str) -> None:
        self._request("DELETE", f"/tenants/current/members/{user_id}")

    def list_groups(self, *, skip: int = 0, limit: int = 50) -> dict[str, Any]:
        return self._request("GET", "/groups", params={"skip": skip, "limit": limit}).json()

    def create_group(self, name: str, description: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name}
        if description is not None:
            payload["description"] = description
        return self._request("POST", "/groups", json=payload).json()

    def update_group(
        self,
        group_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if name is not None:
            payload["name"] = name
        if description is not None:
            payload["description"] = description
        return self._request("PATCH", f"/groups/{group_id}", json=payload).json()

    def delete_group(self, group_id: str) -> None:
        self._request("DELETE", f"/groups/{group_id}")

    def list_group_members(self, group_id: str) -> dict[str, Any]:
        return self._request("GET", f"/groups/{group_id}/members").json()

    def add_group_member(self, group_id: str, user_id: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/groups/{group_id}/members",
            json={"user_id": user_id},
        ).json()

    def remove_group_member(self, group_id: str, user_id: str) -> None:
        self._request("DELETE", f"/groups/{group_id}/members/{user_id}")

    def list_invites(self, tenant_id: str, *, skip: int = 0, limit: int = 50) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/tenants/{tenant_id}/invites",
            params={"skip": skip, "limit": limit},
        ).json()

    def create_invite(
        self,
        tenant_id: str,
        *,
        email: str | None = None,
        role: str = "member",
        group_id: str | None = None,
        max_uses: int = 1,
        expires_in_hours: int = 72,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "role": role,
            "max_uses": max_uses,
            "expires_in_hours": expires_in_hours,
        }
        if email:
            payload["email"] = email
        if group_id:
            payload["group_id"] = group_id
        return self._request("POST", f"/tenants/{tenant_id}/invites", json=payload).json()

    def resend_invite(self, tenant_id: str, invite_id: str) -> dict[str, Any]:
        return self._request("POST", f"/tenants/{tenant_id}/invites/{invite_id}/resend").json()

    def revoke_invite(self, tenant_id: str, invite_id: str) -> None:
        self._request("DELETE", f"/tenants/{tenant_id}/invites/{invite_id}")

    def list_audit_logs(
        self,
        *,
        skip: int = 0,
        limit: int = 50,
        event_type: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"skip": skip, "limit": limit}
        if event_type:
            params["event_type"] = event_type
        if user_id:
            params["user_id"] = user_id
        return self._request("GET", "/audit", params=params).json()

    def verify_audit_chain(self) -> dict[str, Any]:
        return self._request("GET", "/audit/verify").json()

    def list_audit_alerts(self, *, skip: int = 0, limit: int = 50) -> dict[str, Any]:
        return self._request("GET", "/audit/alerts", params={"skip": skip, "limit": limit}).json()

    # ── Platform Admin (Superadmin) ─────────────────────────────────────

    def get_platform_stats(self) -> dict[str, Any]:
        return self._request("GET", "/platform/stats").json()

    def list_platform_tenants(
        self,
        *,
        skip: int = 0,
        limit: int = 50,
        status_filter: str = "active",
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/platform/tenants",
            params={"skip": skip, "limit": limit, "status_filter": status_filter},
        ).json()

    def update_platform_tenant(self, tenant_id: str, status: str) -> dict[str, Any]:
        return self._request(
            "PATCH",
            f"/platform/tenants/{tenant_id}",
            json={"status": status},
        ).json()

    def delete_platform_tenant(self, tenant_id: str, *, force: bool = False) -> None:
        self._request("DELETE", f"/platform/tenants/{tenant_id}", params={"force": force})

    def invite_tenant_admin(
        self,
        *,
        email: str,
        tenant_name: str,
        tenant_slug: str,
        expires_in_hours: int = 72,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/platform/tenant-admins/invite",
            json={
                "email": email,
                "tenant_name": tenant_name,
                "tenant_slug": tenant_slug,
                "expires_in_hours": expires_in_hours,
            },
        ).json()

    def list_tenant_admin_invites(self, *, skip: int = 0, limit: int = 50) -> dict[str, Any]:
        return self._request(
            "GET",
            "/platform/tenant-admins/invites",
            params={"skip": skip, "limit": limit},
        ).json()

    def resend_tenant_admin_invite(self, invite_id: str) -> dict[str, Any]:
        return self._request("POST", f"/platform/tenant-admins/invites/{invite_id}/resend").json()
