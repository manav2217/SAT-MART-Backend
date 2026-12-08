"""Sending push notifications through Firebase Cloud Messaging (HTTP v1).

No SDK: a short-lived signed token is exchanged for an access token, which is
kept until shortly before it expires.
"""

import asyncio
import json
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

import httpx
import jwt

from app.core.config import Settings, get_settings
from app.modules.notifications.messages import Message

TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an address, not a secret
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
MAX_PARALLEL = 20


class PushError(Exception):
    """Push could not be sent at all (not: one device refused it)."""


@dataclass(frozen=True)
class SendResult:
    token: str
    ok: bool
    # The device is gone (app removed, token expired): forget the token.
    dead: bool = False
    error: str | None = None


class PushSender(Protocol):
    async def send(
        self, tokens: list[str], message: Message, *, link: str | None = None
    ) -> list[SendResult]: ...


def target(device_id: str) -> dict[str, str]:
    """Firebase is moving from long registration tokens to 22-character
    installation ids. Devices on older app versions still send tokens."""
    is_token = ":" in device_id or len(device_id) > 64
    return {"token": device_id} if is_token else {"fid": device_id}


class FcmSender:
    def __init__(
        self,
        *,
        project_id: str,
        client_email: str,
        private_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._project_id = project_id
        self._client_email = client_email
        self._private_key = private_key
        self._transport = transport
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    async def _token(self, client: httpx.AsyncClient) -> str:
        async with self._lock:
            now = time.time()
            if self._access_token and self._expires_at - 300 > now:
                return self._access_token
            assertion = jwt.encode(
                {
                    "iss": self._client_email,
                    "scope": SCOPE,
                    "aud": TOKEN_URL,
                    "iat": int(now),
                    "exp": int(now) + 3600,
                },
                self._private_key,
                algorithm="RS256",
            )
            response = await client.post(
                TOKEN_URL,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
            if response.status_code >= 300:
                raise PushError(f"Google sign-in answered {response.status_code}")
            body = response.json()
            self._access_token = str(body["access_token"])
            self._expires_at = now + float(body.get("expires_in", 3600))
            return self._access_token

    async def send(
        self, tokens: list[str], message: Message, *, link: str | None = None
    ) -> list[SendResult]:
        if not tokens:
            return []
        url = f"https://fcm.googleapis.com/v1/projects/{self._project_id}/messages:send"
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=15) as client:
                headers = {"Authorization": f"Bearer {await self._token(client)}"}
                gate = asyncio.Semaphore(MAX_PARALLEL)

                async def one(device_id: str) -> SendResult:
                    async with gate:
                        try:
                            response = await client.post(
                                url, headers=headers, json=_body(device_id, message, link)
                            )
                        except httpx.HTTPError as exc:
                            return SendResult(device_id, ok=False, error=type(exc).__name__)
                        return _result(device_id, response)

                return list(await asyncio.gather(*(one(device_id) for device_id in tokens)))
        except httpx.HTTPError as exc:
            raise PushError(f"push service not reachable: {type(exc).__name__}") from exc
        except (ValueError, KeyError, jwt.PyJWTError) as exc:
            raise PushError(f"push sign-in failed: {type(exc).__name__}") from exc


def _body(device_id: str, message: Message, link: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        **target(device_id),
        "notification": {"title": message.title, "body": message.body},
        "data": message.data,
        "android": {
            "priority": "HIGH",
            "notification": {"channel_id": "orders", "sound": "default"},
        },
        "apns": {"payload": {"aps": {"sound": "default"}}},
    }
    if link:
        body["webpush"] = {"fcm_options": {"link": link}}
    return {"message": body}


def _result(device_id: str, response: httpx.Response) -> SendResult:
    if response.status_code < 300:
        return SendResult(device_id, ok=True)
    try:
        error: dict[str, Any] = response.json().get("error") or {}
    except ValueError:
        error = {}
    details: list[dict[str, Any]] = error.get("details") or [{}]
    code = str(details[0].get("errorCode", ""))
    text = str(error.get("message", ""))
    bad_token = (
        response.status_code == 400
        and "INVALID_ARGUMENT" in (code, str(error.get("status", "")))
        and "registration token" in text.lower()
    )
    dead = response.status_code == 404 or code == "UNREGISTERED" or bad_token
    return SendResult(
        device_id, ok=False, dead=dead, error=f"{response.status_code} {code}".strip()
    )


def build_sender(settings: Settings) -> PushSender | None:
    if settings.fcm_service_account is None:
        return None
    try:
        account = json.loads(settings.fcm_service_account.get_secret_value())
        return FcmSender(
            project_id=account["project_id"],
            client_email=account["client_email"],
            private_key=account["private_key"],
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            "FCM_SERVICE_ACCOUNT must be the service account's JSON, with project_id, "
            "client_email and private_key."
        ) from exc


@lru_cache
def get_push_sender() -> PushSender | None:
    """None when push is not set up."""
    return build_sender(get_settings())
