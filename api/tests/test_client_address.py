"""The caller's address, and the API docs, in production."""

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from app.core.client import client_address
from app.core.config import Settings
from app.main import create_app


def request(forwarded: str | None, peer: str = "10.0.0.9") -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


@pytest.mark.parametrize(
    ("forwarded", "hops", "expected"),
    [
        (None, 0, "10.0.0.9"),
        ("203.0.113.7", 0, "10.0.0.9"),  # no proxy trusted: the header is ignored
        ("203.0.113.7", 1, "203.0.113.7"),
        # A caller writing its own header cannot choose the address: only the
        # entry the trusted proxy appended counts.
        ("1.2.3.4, 203.0.113.7", 1, "203.0.113.7"),
        ("1.2.3.4, 203.0.113.7, 198.51.100.2", 2, "203.0.113.7"),
        (None, 1, "10.0.0.9"),  # header missing: fall back to the socket
        (" , ", 1, "10.0.0.9"),
    ],
)
def test_the_address_is_counted_from_the_right(
    forwarded: str | None, hops: int, expected: str
) -> None:
    assert client_address(request(forwarded), hops) == expected


@pytest.mark.parametrize(("environment", "status"), [("local", 200), ("production", 404)])
async def test_api_docs_are_not_published_in_production(environment: str, status: int) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        environment=environment,
        database_url="postgresql+asyncpg://x/y",
        media_backend="supabase",
        auth_jwks_url="https://ref.supabase.co/auth/v1/.well-known/jwks.json",
        auth_issuer="https://ref.supabase.co/auth/v1",
        tasks_token="t" * 44,
        fingerprint_secret="f" * 44,
    )
    app = create_app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == status, path
    assert "/v1/orders" in app.openapi()["paths"]  # the clients' generators still work
