"""Test setup.

Tests that touch the database use a real PostgreSQL, in a database whose name
must end in `_test`. It is created if missing, and its schema is dropped and
rebuilt from the migrations once per test run. Each test then runs inside a
transaction that is rolled back, so tests never see each other's rows.

Start the local database first: `docker compose up -d db` (from `backend/`).
"""

import asyncio
import hashlib
import hmac
import json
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

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.db import SCHEMA, get_session
from app.core.db_roles import API_ROLE
from app.main import create_app
from app.modules.identity.deps import get_token_verifier
from app.modules.identity.tokens import InvalidTokenError, TokenClaims
from app.modules.media.storage import StorageError, get_media_storage
from app.modules.payments import refunds
from app.modules.payments.gateway import RazorpayGateway, get_payment_gateway

API_ROOT = Path(__file__).parent.parent


class FakeTokenVerifier:
    """Accepts `Bearer <subject>`; anything starting with "bad" is rejected.

    The real verifiers are tested on their own in test_tokens.py.
    """

    def __init__(self) -> None:
        self.emails: dict[str, str] = {}
        self.phones: dict[str, str] = {}

    async def verify(self, token: str) -> TokenClaims:
        if token.startswith("bad"):
            raise InvalidTokenError("rejected by the fake verifier")
        return TokenClaims(
            subject=token, phone=self.phones.get(token), email=self.emails.get(token)
        )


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


class FakeRazorpay:
    """Stands in for Razorpay's servers. The API's own Razorpay code runs for real."""

    KEY_SECRET = "test-key-secret"  # noqa: S105 - not a real secret
    WEBHOOK_SECRET = "test-webhook-secret"  # noqa: S105

    def __init__(self) -> None:
        self.down = False
        # Order requests, as sent.
        self.requests: list[dict[str, object]] = []
        # Refund requests, as sent: {"payment_id", "body", "idempotency_key"}.
        self.refund_requests: list[dict[str, object]] = []
        # Refunds Razorpay holds, by id.
        self.refunds: dict[str, dict[str, object]] = {}
        # The status a new refund gets.
        self.new_refund_status = "pending"
        # Refuse refund requests with this description.
        self.refuse_refunds: str | None = None
        # Make the refund, then lose the answer (a crash or a dropped connection).
        self.lose_next_refund_answer = False
        self.gateway = RazorpayGateway(
            key_id="rzp_test_key",
            key_secret=self.KEY_SECRET,
            webhook_secret=self.WEBHOOK_SECRET,
            transport=httpx.MockTransport(self._handle),
        )

    def refunds_of(self, payment_id: str) -> list[dict[str, object]]:
        return [r for r in self.refunds.values() if r["payment_id"] == payment_id]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503, json={"error": {"description": "down"}})
        path = request.url.path.removeprefix("/v1")
        parts = path.strip("/").split("/")
        if request.method == "POST" and parts == ["orders"]:
            body = json.loads(request.content)
            self.requests.append(body)
            return httpx.Response(
                200,
                json={
                    "id": f"order_fake{len(self.requests)}",
                    "amount": body["amount"],
                    "currency": body["currency"],
                },
            )
        if request.method == "POST" and len(parts) == 3 and parts[2] == "refund":
            return self._refund(parts[1], request)
        if request.method == "GET" and len(parts) == 3 and parts[2] == "refunds":
            return httpx.Response(200, json={"count": 0, "items": self.refunds_of(parts[1])})
        if request.method == "GET" and len(parts) == 2 and parts[0] == "refunds":
            found = self.refunds.get(parts[1])
            if found is None:
                return httpx.Response(404, json={"error": {"description": "no such refund"}})
            return httpx.Response(200, json=found)
        return httpx.Response(404, json={"error": {"description": "not faked"}})

    def _refund(self, payment_id: str, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key = request.headers.get("X-Refund-Idempotency")
        self.refund_requests.append(
            {"payment_id": payment_id, "body": body, "idempotency_key": key}
        )
        if self.refuse_refunds:
            return httpx.Response(400, json={"error": {"description": self.refuse_refunds}})
        same_key = [r for r in self.refunds.values() if r["key"] == key and key]
        if same_key:
            return httpx.Response(200, json=same_key[0])
        if any(r["status"] != "failed" for r in self.refunds_of(payment_id)):
            # Like Razorpay: no more than was paid.
            return httpx.Response(
                400, json={"error": {"description": "The payment has been fully refunded"}}
            )
        refund: dict[str, object] = {
            "id": f"rfnd_fake{len(self.refunds) + 1}",
            "payment_id": payment_id,
            "amount": body["amount"],
            "status": self.new_refund_status,
            "key": key,
        }
        self.refunds[str(refund["id"])] = refund
        if self.lose_next_refund_answer:
            self.lose_next_refund_answer = False
            raise httpx.ReadTimeout("answer lost", request=request)
        return httpx.Response(200, json=refund)

    def payment_signature(self, provider_order_id: str, provider_payment_id: str) -> str:
        message = f"{provider_order_id}|{provider_payment_id}".encode()
        return hmac.new(self.KEY_SECRET.encode(), message, hashlib.sha256).hexdigest()

    def webhook(self, event: dict[str, object]) -> tuple[bytes, dict[str, str]]:
        """The body and headers Razorpay would send for this event."""
        body = json.dumps(event).encode()
        signature = hmac.new(self.WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        return body, {"X-Razorpay-Signature": signature, "Content-Type": "application/json"}


async def _no_refund_kick() -> AsyncIterator[None]:
    yield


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


async def _rolled_back_session(*, as_api: bool) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        if as_api:
            # The API's own role, as in production: every test then proves the
            # role's grants and row-level security policies are enough.
            await connection.execute(text(f'SET LOCAL ROLE "{API_ROLE}"'))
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
async def db_session(migrated_database: None) -> AsyncIterator[AsyncSession]:
    """A session, as the API's database role, whose work is rolled back when the test ends."""
    async for session in _rolled_back_session(as_api=True):
        yield session


@pytest.fixture
async def owner_session(migrated_database: None) -> AsyncIterator[AsyncSession]:
    """Like db_session, but as the schema's owner (migrations, operator commands)."""
    async for session in _rolled_back_session(as_api=False):
        yield session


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
def razorpay() -> FakeRazorpay:
    return FakeRazorpay()


@pytest.fixture
async def api(
    app: FastAPI,
    db_session: AsyncSession,
    verifier: FakeTokenVerifier,
    media: FakeMediaStorage,
    razorpay: FakeRazorpay,
) -> AsyncIterator[AsyncClient]:
    """A client wired to the test database and the fake token verifier."""

    async def session_override() -> AsyncIterator[AsyncSession]:
        yield db_session
        await db_session.commit()

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    app.dependency_overrides[get_media_storage] = lambda: media
    app.dependency_overrides[get_payment_gateway] = lambda: razorpay.gateway
    # Tests send refunds themselves (refunds.send_due), on the test's own session.
    app.dependency_overrides[refunds.refund_soon] = _no_refund_kick
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
