"""Who may call /internal/tasks/...: the scheduler, and nobody else.

Two ways, in order of preference:

- **Google OIDC** (production): Cloud Scheduler sends an ID token that Google
  signs for the scheduler's service account. Set TASKS_SERVICE_ACCOUNT (its
  email) and TASKS_AUDIENCE (the API's address). There is no shared secret to
  copy into job configs or leak; each token lasts an hour.
- **A shared token** (TASKS_TOKEN): for local development and for schedulers
  that cannot send OIDC tokens.

Without either, the endpoints answer 404, as if they did not exist.
"""

import asyncio
import hmac
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Annotated, Any

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings
from app.core.errors import AppError

GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"

KeyForToken = Callable[[str], Awaitable[Any]]
SchedulerCheck = Callable[[str], Awaitable[bool]]


@lru_cache
def _google_keys() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(GOOGLE_CERTS_URL, cache_keys=True)


async def _google_key(token: str) -> Any:
    # Fetched over HTTP and cached; kept off the event loop.
    signing_key = await asyncio.to_thread(_google_keys().get_signing_key_from_jwt, token)
    return signing_key.key


def google_oidc_check(
    *, service_account: str, audience: str, key_for_token: KeyForToken = _google_key
) -> SchedulerCheck:
    """Accepts an ID token Google signed for `service_account`, meant for `audience`."""

    async def check(token: str) -> bool:
        try:
            key = await key_for_token(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=audience,
                options={"require": ["exp", "iat", "iss", "aud", "email"]},
            )
        except (jwt.PyJWTError, ValueError):
            return False
        return (
            claims.get("iss") in GOOGLE_ISSUERS
            and claims.get("email") == service_account
            and claims.get("email_verified") is True
        )

    return check


def shared_token_check(expected: str) -> SchedulerCheck:
    async def check(token: str) -> bool:
        return hmac.compare_digest(token.encode(), expected.encode())

    return check


async def _nobody(_: str) -> bool:
    return False


def build_scheduler_check(settings: Settings) -> SchedulerCheck:
    if settings.tasks_service_account and settings.tasks_audience:
        return google_oidc_check(
            service_account=settings.tasks_service_account, audience=settings.tasks_audience
        )
    if settings.tasks_token:
        return shared_token_check(settings.tasks_token.get_secret_value())
    return _nobody


def get_scheduler_check(
    settings: Annotated[Settings, Depends(get_settings)],
) -> SchedulerCheck:
    return build_scheduler_check(settings)


_bearer = HTTPBearer(auto_error=False)


async def require_scheduler(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    check: Annotated[SchedulerCheck, Depends(get_scheduler_check)],
) -> None:
    if credentials is None or not await check(credentials.credentials):
        raise AppError(404, "not_found", "Not found")
