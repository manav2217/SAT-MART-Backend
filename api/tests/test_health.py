from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient

from app.core.db import get_session


class FakeSession:
    """Stands in for a database session; no database is needed for these tests."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def execute(self, *_: Any) -> None:
        if self.fail:
            raise ConnectionError("database is down")


def use_session(app: FastAPI, session: FakeSession) -> None:
    async def override() -> AsyncIterator[FakeSession]:
        yield session

    app.dependency_overrides[get_session] = override


async def test_healthz_is_ok_without_a_database(client: AsyncClient) -> None:
    response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_readyz_is_ok_when_the_database_answers(app: FastAPI, client: AsyncClient) -> None:
    use_session(app, FakeSession())

    response = await client.get("/readyz")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_readyz_is_503_when_the_database_is_down(app: FastAPI, client: AsyncClient) -> None:
    use_session(app, FakeSession(fail=True))

    response = await client.get("/readyz")

    assert response.status_code == 503


async def test_every_response_carries_a_request_id(client: AsyncClient) -> None:
    response = await client.get("/healthz")

    assert len(response.headers["x-request-id"]) == 32


async def test_a_plain_request_id_from_the_caller_is_kept(client: AsyncClient) -> None:
    response = await client.get("/healthz", headers={"x-request-id": "abc-123"})

    assert response.headers["x-request-id"] == "abc-123"


async def test_an_unsafe_request_id_from_the_caller_is_replaced(client: AsyncClient) -> None:
    response = await client.get("/healthz", headers={"x-request-id": "bad id\twith spaces"})

    assert response.headers["x-request-id"] != "bad id\twith spaces"
    assert len(response.headers["x-request-id"]) == 32
