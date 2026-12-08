"""Verifies login tokens issued by the identity provider.

The API never issues or stores passwords or one-time codes. It only checks
that a token was signed by the provider, is meant for this API and has not
expired. Swapping the provider means writing another `TokenVerifier`.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import jwt

from app.core.config import Settings


class InvalidTokenError(Exception):
    pass


@dataclass(frozen=True)
class TokenClaims:
    subject: str
    phone: str | None
    email: str | None


class TokenVerifier(Protocol):
    async def verify(self, token: str) -> TokenClaims: ...


class JwtVerifier:
    def __init__(
        self,
        *,
        key_for_token: Callable[[str], Awaitable[Any]],
        algorithms: Sequence[str],
        issuer: str | None,
        audience: str | None,
    ) -> None:
        self._key_for_token = key_for_token
        self._algorithms = list(algorithms)
        self._issuer = issuer
        self._audience = audience

    async def verify(self, token: str) -> TokenClaims:
        try:
            key = await self._key_for_token(token)
            payload: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=self._algorithms,
                issuer=self._issuer,
                audience=self._audience,
                options={
                    "require": ["exp", "sub"],
                    "verify_aud": self._audience is not None,
                    "verify_iss": self._issuer is not None,
                },
            )
        except jwt.PyJWTError as exc:
            raise InvalidTokenError(str(exc)) from exc

        subject = payload.get("sub")
        if not isinstance(subject, str) or not subject:
            raise InvalidTokenError("token has no subject")
        return TokenClaims(
            subject=subject,
            phone=_text(payload.get("phone")),
            email=_text(payload.get("email")),
        )


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def shared_secret_verifier(secret: str, issuer: str | None, audience: str | None) -> JwtVerifier:
    """For providers that sign tokens with a secret shared with this API (HS256)."""

    async def key_for_token(_: str) -> str:
        return secret

    return JwtVerifier(
        key_for_token=key_for_token, algorithms=["HS256"], issuer=issuer, audience=audience
    )


def jwks_verifier(jwks_url: str, issuer: str | None, audience: str | None) -> JwtVerifier:
    """For providers that sign with a private key and publish the public keys."""
    client = jwt.PyJWKClient(jwks_url, cache_keys=True)

    async def key_for_token(token: str) -> Any:
        # The client fetches over HTTP (and caches), so keep it off the event loop.
        signing_key = await asyncio.to_thread(client.get_signing_key_from_jwt, token)
        return signing_key.key

    return JwtVerifier(
        key_for_token=key_for_token,
        algorithms=["ES256", "RS256"],
        issuer=issuer,
        audience=audience,
    )


def build_verifier(settings: Settings) -> TokenVerifier:
    if settings.auth_jwks_url:
        return jwks_verifier(settings.auth_jwks_url, settings.auth_issuer, settings.auth_audience)
    if settings.auth_jwt_secret:
        return shared_secret_verifier(
            settings.auth_jwt_secret.get_secret_value(),
            settings.auth_issuer,
            settings.auth_audience,
        )
    raise RuntimeError("Login is not configured: set AUTH_JWKS_URL or AUTH_JWT_SECRET.")
