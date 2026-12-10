"""One error format for the whole API: RFC 9457 problem details.

Every error response looks like:

    {"type": "about:blank", "title": "...", "status": 404,
     "code": "store.not_found", "detail": "...", "request_id": "..."}

`code` is stable and machine-readable; clients map it to their own wording.
"""

import contextlib
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from app.core.logging import request_id_var

logger = logging.getLogger(__name__)

PROBLEM_MEDIA_TYPE = "application/problem+json"


class AppError(Exception):
    """An error the API reports to the caller on purpose."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str | None = None,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(title)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.headers = headers
        # Extra machine-readable fields for the response, e.g. {"item_id": "..."}.
        self.extra = extra or {}


def unauthorized(detail: str = "Sign in and try again.") -> AppError:
    return AppError(
        401, "auth.invalid_token", "Not signed in", detail, headers={"WWW-Authenticate": "Bearer"}
    )


def forbidden() -> AppError:
    return AppError(403, "auth.forbidden", "Not allowed", "Your role does not allow this.")


def not_found(what: str) -> AppError:
    return AppError(404, f"{what}.not_found", f"{what.capitalize()} not found")


def conflict(code: str, title: str) -> AppError:
    return AppError(409, code, title)


def problem(
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": title,
        "status": status,
        "code": code,
        "request_id": request_id_var.get(),
    }
    if detail:
        body["detail"] = detail
    body.update(extra)
    return JSONResponse(body, status_code=status, headers=headers, media_type=PROBLEM_MEDIA_TYPE)


async def _handle_app_error(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, AppError)  # noqa: S101 - registered for AppError only
    return problem(exc.status, exc.code, exc.title, exc.detail, exc.headers, **exc.extra)


async def _handle_validation_error(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    errors = [
        {"field": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
        for error in jsonable_encoder(exc.errors())
    ]
    return problem(
        422, "request.invalid", "The request is not valid", "Check the fields.", errors=errors
    )


_LOGGED = "_satmart_logged"


def log_unexpected(exc: BaseException) -> None:
    """Logs a crash with its trace, once, even if two layers see the same error."""
    if getattr(exc, _LOGGED, False):
        return
    logger.error("unhandled error", exc_info=exc)
    # A few built-in errors refuse new attributes; they may then be logged twice.
    with contextlib.suppress(AttributeError):
        setattr(exc, _LOGGED, True)


def server_error() -> JSONResponse:
    return problem(500, "server.error", "Something went wrong on our side")


async def _handle_unexpected_error(_: Request, exc: Exception) -> Response:
    # Normally RequestContextMiddleware answers crashes, while the request id is
    # still known. This is the last resort for an error raised outside it.
    log_unexpected(exc)
    return server_error()


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)
