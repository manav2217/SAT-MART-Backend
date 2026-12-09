"""The scheduler signs in with a Google OIDC token, or a shared token (B12)."""

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import AsyncClient

from app.modules.tasks.auth import (
    get_scheduler_check,
    google_oidc_check,
    shared_token_check,
)

SCHEDULER = "satmart-scheduler@project.iam.gserviceaccount.com"
AUDIENCE = "https://api.example.in"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def google_token(key: Any = KEY, **changes: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": AUDIENCE,
        "email": SCHEDULER,
        "email_verified": True,
        "sub": "1234567890",
        "iat": now,
        "exp": now + 3600,
    } | changes
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


async def public_key(_: str) -> Any:
    return KEY.public_key()


check = google_oidc_check(service_account=SCHEDULER, audience=AUDIENCE, key_for_token=public_key)


async def test_a_token_google_signed_for_the_scheduler_is_accepted() -> None:
    assert await check(google_token())
    assert await check(google_token(iss="accounts.google.com"))


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(google_token(key=OTHER_KEY), id="signed by someone else"),
        pytest.param(google_token(aud="https://other.run.app"), id="for another service"),
        pytest.param(
            google_token(email="intruder@evil.iam.gserviceaccount.com"), id="other account"
        ),
        pytest.param(google_token(email_verified=False), id="email not verified"),
        pytest.param(google_token(email=None), id="no email"),
        pytest.param(google_token(iss="https://evil.example"), id="not from Google"),
        pytest.param(google_token(exp=int(time.time()) - 60), id="expired"),
        pytest.param("not-a-token", id="garbage"),
    ],
)
async def test_other_tokens_are_refused(token: str) -> None:
    assert not await check(token)


async def test_a_shared_token_is_compared_exactly() -> None:
    shared = shared_token_check("scheduler-token")
    assert await shared("scheduler-token")
    assert not await shared("scheduler-token ")
    assert not await shared("")


async def test_the_task_endpoints_take_the_oidc_token(app: FastAPI, api: AsyncClient) -> None:
    app.dependency_overrides[get_scheduler_check] = lambda: check
    url = "/internal/tasks/expire-orders"

    assert (await api.post(url)).status_code == 404
    bad = await api.post(url, headers={"Authorization": f"Bearer {google_token(key=OTHER_KEY)}"})
    assert bad.status_code == 404
    good = await api.post(url, headers={"Authorization": f"Bearer {google_token()}"})
    assert (good.status_code, good.json()) == (200, {"expired": 0})
