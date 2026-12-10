"""Gives every request an id, returns it in a header, logs one line per request,
and answers crashes with a 500 that carries the same id as their logged trace."""

import logging
import re
import time
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import AppError, log_unexpected, problem, server_error
from app.core.logging import request_id_var, tenant_id_var

logger = logging.getLogger("app.request")

REQUEST_ID_HEADER = b"x-request-id"
# A caller-supplied id is only trusted if it is short and plain.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied = dict(scope["headers"]).get(REQUEST_ID_HEADER, b"").decode("latin-1")
        request_id = supplied if _SAFE_REQUEST_ID.match(supplied) else uuid4().hex
        request_token = request_id_var.set(request_id)
        tenant_token = tenant_id_var.set(None)
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                headers = list(message.get("headers", []))
                headers.append((REQUEST_ID_HEADER, request_id.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            # A crash is answered here, not by the framework's outer handler: out
            # there the request id is already cleared, so the trace and the 500
            # answer would carry no id to find each other by.
            log_unexpected(exc)
            if response_started:
                # Half an answer is already sent; nothing better can follow.
                raise
            await server_error()(scope, receive, send_with_request_id)
        finally:
            logger.info(
                "request",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            tenant_id_var.reset(tenant_token)
            request_id_var.reset(request_token)


# How much a request body may hold. Checked before the body is read, from
# Content-Length, and again while it streams in, for callers that send none.
MAX_BODY_BYTES = 1024 * 1024
# Routes that need more: an image upload (its own limit is 5 MB, checked in the
# route) and a sync batch (up to 1000 items).
_LARGER_BODIES: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"^/v1/admin/stores/[^/]+/images$"), 5 * 1024 * 1024 + 64 * 1024),
    (re.compile(r"^/v1/agent/sync-runs/[^/]+/items$"), 4 * 1024 * 1024),
]


def body_limit(path: str) -> int:
    for pattern, limit in _LARGER_BODIES:
        if pattern.match(path):
            return limit
    return MAX_BODY_BYTES


def _too_large(limit: int) -> AppError:
    return AppError(
        413,
        "request.too_large",
        "The request is too large",
        f"The limit is {limit // 1024} KB.",
    )


class BodySizeLimitMiddleware:
    """Refuses request bodies above body_limit() with 413, before parsing them."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope["path"])
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            error = _too_large(limit)
            response = problem(error.status, error.code, error.title, error.detail)
            await response(scope, receive, send)
            return

        received = 0

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Raised inside the route, so the API's error handler answers.
                    raise _too_large(limit)
            return message

        await self.app(scope, counting_receive, send)
