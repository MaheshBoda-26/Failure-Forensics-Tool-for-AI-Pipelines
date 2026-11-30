"""ASGI request limits enforced before authentication and request parsing."""

import asyncio
import hashlib
import math

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from forensics.config import get_settings
from forensics.rate_limit import get_rate_limiter

# Sharing a bounded set of buckets prevents unbounded database growth when
# clients change addresses. Tenant IDs cannot contain the prefix separator.
_CLIENT_BUCKETS = 4096
_BODY_METHODS = frozenset(("POST", "PUT", "PATCH", "DELETE"))


class RequestLimitsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        path = scope["path"]
        method = scope["method"]
        headers = Headers(scope=scope)
        length = headers.get("content-length")
        maximum = settings.request_max_body_bytes
        declared = 0
        if length is not None:
            try:
                declared = int(length)
                if declared < 0:
                    raise ValueError
            except ValueError:
                response = JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)
                await response(scope, receive, send)
                return
            if declared > maximum:
                await self._too_large(scope, receive, send)
                return

        has_body = declared > 0 or "transfer-encoding" in headers
        public_read = (
            method in ("GET", "HEAD")
            and not has_body
            and (path in ("/", "/health") or path.startswith(("/assets/", "/static/")))
        )
        if not public_read:
            peer = scope.get("client")
            address = peer[0] if peer else ""
            key = hashlib.blake2s(address.encode(), digest_size=2).digest()
            bucket = int.from_bytes(key, "big") % _CLIENT_BUCKETS
            allowed, retry_after = await asyncio.to_thread(
                _consume_client_bucket,
                bucket,
                settings.pre_auth_requests_per_minute,
                settings.pre_auth_burst,
            )
            if not allowed:
                response = JSONResponse(
                    {"detail": "Request rate limit exceeded"},
                    status_code=429,
                    headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
                )
                await response(scope, receive, send)
                return

        if method not in _BODY_METHODS and not has_body:
            await self.app(scope, receive, send)
            return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > maximum:
                await self._too_large(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        buffered: Message | None = {"type": "http.request", "body": bytes(body), "more_body": False}
        del body

        async def replay_body() -> Message:
            nonlocal buffered
            if buffered is None:
                return await receive()
            message, buffered = buffered, None
            return message

        await self.app(scope, replay_body, send)

    @staticmethod
    async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse({"detail": "Request body is too large"}, status_code=413)
        await response(scope, receive, send)


def _consume_client_bucket(bucket: int, sustained: int, burst: int) -> tuple[bool, float]:
    return get_rate_limiter().try_consume(
        f"pre-auth:{bucket}", requests_per_minute=sustained, burst=burst
    )
