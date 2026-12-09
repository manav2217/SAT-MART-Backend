"""Request bodies above the limit are refused before they are parsed (B14)."""

from collections.abc import AsyncIterator

from httpx import AsyncClient

from app.core.middleware import MAX_BODY_BYTES, body_limit


def test_larger_limits_only_where_needed() -> None:
    assert body_limit("/v1/app-errors") == MAX_BODY_BYTES
    assert body_limit("/v1/admin/stores/abc/items") == MAX_BODY_BYTES
    assert body_limit("/v1/admin/stores/abc/images") > 5 * 1024 * 1024
    assert body_limit("/v1/agent/sync-runs/abc/items") > MAX_BODY_BYTES
    assert body_limit("/v1/admin/stores/abc/images/extra") == MAX_BODY_BYTES


async def test_a_declared_large_body_is_refused_unread(client: AsyncClient) -> None:
    response = await client.post(
        "/v1/app-errors",
        content=b"{" + b" " * MAX_BODY_BYTES + b"}",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == "request.too_large"
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.headers["x-request-id"]


async def test_a_streamed_large_body_is_cut_off(client: AsyncClient) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(3):
            yield b" " * (MAX_BODY_BYTES // 2)

    # The webhook reads its body itself, so the cut-off happens mid-stream.
    response = await client.post(
        "/v1/webhooks/razorpay", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json()["code"] == "request.too_large"


async def test_a_small_body_passes(client: AsyncClient) -> None:
    response = await client.post(
        "/v1/webhooks/razorpay", content=b"{}", headers={"Content-Type": "application/json"}
    )
    # Refused for its signature, not for its size.
    assert response.status_code == 401
