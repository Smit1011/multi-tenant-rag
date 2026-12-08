from __future__ import annotations

import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import get_logger, request_id_ctx

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_HEADER_BYTES = b"x-request-id"

logger = get_logger(__name__)


class RequestIdMiddleware:
    """Pure ASGI middleware for request-ID propagation without BaseHTTPMiddleware task-group races."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id: str | None = None
        for name, value in scope.get("headers", ()):
            if name.lower() == _REQUEST_ID_HEADER_BYTES:
                request_id = value.decode("latin-1")
                break
        if not request_id:
            request_id = uuid.uuid4().hex

        token = request_id_ctx.set(request_id)
        started = time.perf_counter()
        method = scope.get("method", "")
        path = scope.get("path", "")

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", ()))
                headers.append((_REQUEST_ID_HEADER_BYTES, request_id.encode("latin-1")))
                message = {**message, "headers": headers}
                elapsed_ms = (time.perf_counter() - started) * 1000
                logger.info("%s %s -> %s in %.1fms", method, path, message["status"], elapsed_ms)
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.exception("%s %s failed after %.1fms", method, path, elapsed_ms)
            raise
        finally:
            request_id_ctx.reset(token)
