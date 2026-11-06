from __future__ import annotations

import httpx
import pytest
from app import main as main_module


async def test_root_returns_message(client: httpx.AsyncClient) -> None:
    response = await client.get("/")

    assert response.status_code == 200
    assert "API is running" in response.json()["message"]
    assert response.headers.get("X-Request-ID")


async def test_request_id_is_echoed(client: httpx.AsyncClient) -> None:
    response = await client.get("/", headers={"X-Request-ID": "test-request-id"})

    assert response.headers["X-Request-ID"] == "test-request-id"


async def test_health_ok_when_db_reachable(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_check() -> None:
        return None

    monkeypatch.setattr(main_module, "check_db_connection", fake_check)

    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok"}


async def test_health_degraded_when_db_unreachable(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing_check() -> None:
        raise RuntimeError("connection refused")

    monkeypatch.setattr(main_module, "check_db_connection", failing_check)

    response = await client.get("/health")

    assert response.status_code == 503
    assert response.json()["detail"]["db"] == "unavailable"
