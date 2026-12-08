from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.modules.identity.models import User
from tests.conftest import FakeTokenVerifier, as_user


async def test_without_a_token_the_answer_is_401_in_the_standard_error_format(
    api: AsyncClient,
) -> None:
    response = await api.get("/v1/me")

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["www-authenticate"] == "Bearer"
    body = response.json()
    assert body["code"] == "auth.invalid_token"
    assert body["status"] == 401
    assert body["request_id"] == response.headers["x-request-id"]


async def test_an_invalid_token_is_401(api: AsyncClient) -> None:
    response = await api.get("/v1/me", headers=as_user("bad-token"))

    assert response.status_code == 401
    assert response.json()["code"] == "auth.invalid_token"


async def test_the_first_request_creates_the_user_and_later_ones_reuse_it(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    first = await api.get("/v1/me", headers=as_user("subject-1"))
    second = await api.get("/v1/me", headers=as_user("subject-1"))

    assert first.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    count = await db_session.scalar(
        select(func.count()).select_from(User).where(User.auth_subject == "subject-1")
    )
    assert count == 1


async def test_different_people_get_different_users(api: AsyncClient) -> None:
    one = await api.get("/v1/me", headers=as_user("subject-1"))
    two = await api.get("/v1/me", headers=as_user("subject-2"))

    assert one.json()["id"] != two.json()["id"]


async def test_email_follows_the_identity_provider(
    api: AsyncClient, verifier: FakeTokenVerifier
) -> None:
    verifier.emails["subject-1"] = "old@example.test"
    await api.get("/v1/me", headers=as_user("subject-1"))

    verifier.emails["subject-1"] = "new@example.test"
    response = await api.get("/v1/me", headers=as_user("subject-1"))

    assert response.json()["email"] == "new@example.test"


def test_ids_are_version_7_and_sort_by_creation_time() -> None:
    ids = [uuid7() for _ in range(50)]

    assert all(value.version == 7 for value in ids)
    assert len(set(ids)) == 50
    # The leading 48 bits are the millisecond timestamp, so they never go backwards.
    timestamps = [value.int >> 80 for value in ids]
    assert timestamps == sorted(timestamps)
