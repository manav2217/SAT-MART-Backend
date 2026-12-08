"""The push that follows a request, with real database sessions.

Every other test shares one rolled-back transaction with the API, which hides
the one thing that matters here: the send must start only after the request's
own transaction is committed, or it would find nothing to send. So this test
commits for real, and empties the tables again when it is done.
"""

import asyncio

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.core.db import Base, get_engine, get_sessionmaker
from app.modules.identity.deps import get_token_verifier
from app.modules.notifications import kick
from app.modules.notifications.models import OutboxEvent
from tests.conftest import FakeTokenVerifier
from tests.test_notifications import FakeSender, device, register
from tests.test_orders import cart, placed
from tests.test_staff_orders import a_shop, move


async def test_the_push_is_sent_once_the_change_is_saved(
    app: FastAPI,
    migrated_database: None,
    verifier: FakeTokenVerifier,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    sender = FakeSender()
    monkeypatch.setattr(kick, "get_push_sender", lambda: sender)
    app.dependency_overrides[get_token_verifier] = lambda: verifier

    async def settled() -> None:
        for _ in range(200):
            await asyncio.sleep(0.01)
            if not kick.running:
                return
        raise AssertionError("the send did not finish")

    try:
        async with get_sessionmaker()() as session:
            shop, salt = await a_shop(session, "kick-mart")
            await session.commit()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
            assert (await register(api, shop.owner, "dashboard")).status_code == 204
            assert (await register(api, "asha")).status_code == 204

            order = await placed(api, shop, cart((salt, 1)))
            await settled()
            assert sender.titles_for(device(shop.owner)) == ["New order #1001 · ₹27"]

            await move(api, shop, order["id"], "confirmed")
            await settled()
            assert sender.titles_for(device("asha")) == ["Order #1001 confirmed"]

        async with get_sessionmaker()() as session:
            events = list(await session.scalars(select(OutboxEvent)))
            assert len(events) == 2
            assert all(event.done_at is not None for event in events)
    finally:
        tables = ", ".join(
            f'"{table.schema}"."{table.name}"' for table in Base.metadata.sorted_tables
        )
        async with get_engine().begin() as connection:
            await connection.execute(text(f"TRUNCATE {tables} CASCADE"))
        await get_engine().dispose()
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()
