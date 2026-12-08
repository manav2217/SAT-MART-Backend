"""Test setup.

Tests that touch the database use a real PostgreSQL, in a database whose name
must end in `_test`. It is created if missing, and its schema is dropped and
rebuilt from the migrations once per test run. Each test then runs inside a
transaction that is rolled back, so tests never see each other's rows.

Start the local database first: `docker compose up -d db` (from `backend/`).
"""

import asyncio
import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://satmart:satmart@localhost:5433/satmart_test"
)
# Settings are read at import time, so these must be set before the app is imported.
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["MEDIA_BACKEND"] = "local"
os.environ["MEDIA_LOCAL_DIR"] = tempfile.mkdtemp(prefix="satmart-test-media-")

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.db import SCHEMA, get_session
from app.main import create_app
from app.modules.identity.deps import get_token_verifier
from app.modules.identity.tokens import InvalidTokenError, TokenClaims
from app.modules.media.storage import StorageError, get_media_storage

API_ROOT = Path(__file__).parent.parent


class FakeTokenVerifier:
    """Accepts `Bearer <subject>`; anything starting with "bad" is rejected.

    The real verifiers are tested on their own in test_tokens.py.
    """

    def __init__(self) -> None:
        self.emails: dict[str, str] = {}

    async def verify(self, token: str) -> TokenClaims:
        if token.startswith("bad"):
            raise InvalidTokenError("rejected by the fake verifier")
        return TokenClaims(subject=token, phone=None, email=self.emails.get(token))


class FakeMediaStorage:
    """Keeps uploads in memory. `fail = True` makes the image host unreachable."""

    def __init__(self) -> None:
        self.saved: dict[str, tuple[bytes, str]] = {}
        self.fail = False

    async def save(self, path: str, data: bytes, content_type: str) -> None:
        if self.fail:
            raise StorageError("down")
        self.saved[path] = (data, content_type)

    def public_url(self, path: str) -> str:
        return f"https://img.test/{path}"


def as_user(subject: str) -> dict[str, str]:
    """Request headers for a signed-in user."""
    return {"Authorization": f"Bearer {subject}"}


async def _prepare_database() -> None:
    url = make_url(TEST_DATABASE_URL)
    name = url.database or ""
    if not name.endswith("_test"):
        raise RuntimeError(f"Refusing to run tests against database {name!r}: not a *_test name.")

    # CREATE DATABASE cannot run inside a transaction, hence AUTOCOMMIT.
    admin = create_async_engine(
        url.set(database="postgres"), poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )
    async with admin.connect() as connection:
        exists = await connection.scalar(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
        )
        if not exists:
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
    await admin.dispose()

    engine = create_async_engine(url, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
    await engine.dispose()


@pytest.fixture(scope="session")
def migrated_database() -> None:
    """A clean test database, built by running every migration."""
    asyncio.run(_prepare_database())
    config = Config(str(API_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(API_ROOT / "migrations"))
    command.upgrade(config, "head")


@pytest.fixture
async def db_session(migrated_database: None) -> AsyncIterator[AsyncSession]:
    """A session whose work is rolled back when the test ends."""
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
    await engine.dispose()


@pytest.fixture
def app() -> FastAPI:
    return create_app()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """A client for endpoints that need no database and no login."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def verifier() -> FakeTokenVerifier:
    return FakeTokenVerifier()


@pytest.fixture
def media() -> FakeMediaStorage:
    return FakeMediaStorage()


@pytest.fixture
async def api(
    app: FastAPI, db_session: AsyncSession, verifier: FakeTokenVerifier, media: FakeMediaStorage
) -> AsyncIterator[AsyncClient]:
    """A client wired to the test database and the fake token verifier."""

    async def session_override() -> AsyncIterator[AsyncSession]:
        yield db_session
        await db_session.commit()

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    app.dependency_overrides[get_media_storage] = lambda: media
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
