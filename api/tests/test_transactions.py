"""A request reports success only once its changes are saved."""

from collections.abc import AsyncIterator

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.identity.deps import get_token_verifier
from tests.conftest import FakeTokenVerifier, as_user


async def test_a_failed_commit_is_not_reported_as_success(
    app: FastAPI, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    async def failing_commit() -> AsyncIterator[AsyncSession]:
        yield db_session
        raise ConnectionError("the database dropped the connection during commit")

    app.dependency_overrides[get_session] = failing_commit
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as api:
        response = await api.patch("/v1/me", json={"full_name": "Asha"}, headers=as_user("asha"))

    assert response.status_code == 500
