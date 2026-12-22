"""Request correlation ID middleware."""

from __future__ import annotations

from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from caresaar_api.utils.logging import request_id_ctx


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Ensure every request carries a safe diagnostic correlation ID."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming_id = request.headers.get("X-Request-ID", "").strip()
        request_id = incoming_id[:64] if incoming_id else str(uuid4())
        token = request_id_ctx.set(request_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = request_id
            if request.url.path.startswith("/api/v1/"):
                response.headers.setdefault("Cache-Control", "private, no-store")
            return response
        finally:
            request_id_ctx.reset(token)
