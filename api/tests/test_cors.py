"""Which web pages may call the API from a browser."""

from collections.abc import AsyncIterator, Iterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.main import create_app
from app.modules.identity.deps import get_token_verifier
from tests.conftest import FakeTokenVerifier

DASHBOARD = "https://dashboard.example.in"


@pytest.fixture
def allow(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("CORS_ORIGINS", f"{DASHBOARD}/, http://localhost:5173")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
async def browser(allow: None, verifier: FakeTokenVerifier) -> AsyncIterator[AsyncClient]:
    app = create_app()
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def preflight(origin: str, method: str = "POST", headers: str = "authorization,content-type"):
    return {
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": headers,
    }


async def test_a_named_site_may_call_the_api(browser: AsyncClient) -> None:
    asked = await browser.options("/v1/me", headers=preflight(DASHBOARD, "PATCH"))

    assert asked.status_code == 200
    assert asked.headers["access-control-allow-origin"] == DASHBOARD
    assert "PATCH" in asked.headers["access-control-allow-methods"]
    # Logins are sent in a header, so the browser is never told to send cookies.
    assert "access-control-allow-credentials" not in asked.headers


async def test_a_refusal_can_still_be_read_by_the_page(browser: AsyncClient) -> None:
    # Without the header on error replies the dashboard would see "network
    # error" in place of "please sign in again".
    response = await browser.get("/v1/me", headers={"Origin": DASHBOARD})

    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == DASHBOARD
    assert "x-request-id" in response.headers["access-control-expose-headers"].lower()
    assert response.json()["code"] == "auth.invalid_token"


async def test_any_other_site_is_not_let_in(browser: AsyncClient) -> None:
    asked = await browser.options("/v1/me", headers=preflight("https://evil.example"))
    assert asked.status_code == 400
    assert "access-control-allow-origin" not in asked.headers

    response = await browser.get("/healthz", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


async def test_a_header_the_api_does_not_use_is_refused(browser: AsyncClient) -> None:
    asked = await browser.options("/v1/me", headers=preflight(DASHBOARD, headers="x-anything"))
    assert asked.status_code == 400


async def test_with_nothing_set_no_site_is_let_in(client: AsyncClient) -> None:
    asked = await client.options("/v1/me", headers=preflight(DASHBOARD))
    assert "access-control-allow-origin" not in asked.headers


@pytest.mark.parametrize("value", ["*", "https://*.example.in", "dashboard.example.in"])
def test_only_exact_addresses_are_accepted(value: str) -> None:
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        Settings(database_url="postgresql+asyncpg://x/y", cors_origins=value)
