"""Image upload: what is accepted, where it is stored, and the storage backends."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.media.storage import (
    LocalStorage,
    StorageError,
    SupabaseStorage,
    build_storage,
)
from app.modules.tenancy.permissions import Role
from tests.conftest import FakeMediaStorage, as_user
from tests.helpers import add_member, make_shop

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 64


@pytest.mark.parametrize(
    ("data", "content_type", "extension"),
    [(JPEG, "image/jpeg", "jpg"), (PNG, "image/png", "png"), (WEBP, "image/webp", "webp")],
)
async def test_staff_upload_an_image(
    api: AsyncClient,
    db_session: AsyncSession,
    media: FakeMediaStorage,
    data: bytes,
    content_type: str,
    extension: str,
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.post(
        f"{shop.admin}/images",
        content=data,
        # What the caller claims is ignored; the bytes decide.
        headers=as_user(shop.owner) | {"Content-Type": "text/plain"},
    )

    assert response.status_code == 201
    path = response.json()["path"]
    assert path.startswith(f"{shop.tenant_id}/{shop.store_id}/")
    assert path.endswith(f".{extension}")
    assert response.json()["url"] == f"https://img.test/{path}"
    assert media.saved == {path: (data, content_type)}

    # The path that comes back can be saved on a category.
    category = await api.post(
        f"{shop.admin}/categories",
        json={"name": "Kirana", "image_path": path},
        headers=as_user(shop.owner),
    )
    assert category.status_code == 201


@pytest.mark.parametrize(
    "data", [b"", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"GIF89a" + b"\x00" * 32, b"MZ"]
)
async def test_a_file_that_is_not_an_allowed_image_is_refused(
    api: AsyncClient, db_session: AsyncSession, media: FakeMediaStorage, data: bytes
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.post(
        f"{shop.admin}/images",
        content=data,
        headers=as_user(shop.owner) | {"Content-Type": "image/jpeg"},
    )

    assert response.status_code == 415
    assert response.json()["code"] == "image.unsupported_type"
    assert media.saved == {}


async def test_an_image_over_the_limit_is_refused(
    api: AsyncClient, db_session: AsyncSession, media: FakeMediaStorage
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.post(
        f"{shop.admin}/images",
        content=JPEG + b"\x00" * (5 * 1024 * 1024),
        headers=as_user(shop.owner),
    )

    assert response.status_code == 413
    assert response.json()["code"] == "image.too_large"
    assert media.saved == {}


async def test_an_image_over_the_limit_is_refused_even_without_a_declared_length(
    api: AsyncClient, db_session: AsyncSession, media: FakeMediaStorage
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    # A generator body is sent without a Content-Length header.
    async def chunks() -> AsyncIterator[bytes]:
        yield JPEG
        for _ in range(6):
            yield b"\x00" * (1024 * 1024)

    response = await api.post(f"{shop.admin}/images", content=chunks(), headers=as_user(shop.owner))

    assert response.status_code == 413
    assert media.saved == {}


async def test_a_storage_failure_is_reported_as_temporary(
    api: AsyncClient, db_session: AsyncSession, media: FakeMediaStorage
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    media.fail = True

    response = await api.post(f"{shop.admin}/images", content=JPEG, headers=as_user(shop.owner))

    assert response.status_code == 502
    assert response.json()["code"] == "image.storage_unavailable"


async def test_who_may_upload(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    await add_member(db_session, shop, "rider", Role.DELIVERY)

    assert (await api.post(f"{shop.admin}/images", content=JPEG)).status_code == 401
    assert (
        await api.post(f"{shop.admin}/images", content=JPEG, headers=as_user("rider"))
    ).status_code == 403
    assert (
        await api.post(f"{other.admin}/images", content=JPEG, headers=as_user(shop.owner))
    ).status_code == 404


# --- storage backends -------------------------------------------------------


async def test_local_storage_writes_the_file(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path, "http://localhost:8000/media/")

    await storage.save("t/s/a.jpg", JPEG, "image/jpeg")

    assert (tmp_path / "t" / "s" / "a.jpg").read_bytes() == JPEG
    assert storage.public_url("t/s/a.jpg") == "http://localhost:8000/media/t/s/a.jpg"


async def test_supabase_storage_uploads_with_the_service_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"Key": "images/t/s/a.jpg"})

    storage = SupabaseStorage(
        supabase_url="https://ref.supabase.co/",
        service_key="service-key",
        bucket="images",
        transport=httpx.MockTransport(handler),
    )

    await storage.save("t/s/a.jpg", JPEG, "image/jpeg")

    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "https://ref.supabase.co/storage/v1/object/images/t/s/a.jpg"
    assert request.headers["authorization"] == "Bearer service-key"
    assert request.headers["content-type"] == "image/jpeg"
    assert request.content == JPEG
    assert (
        storage.public_url("t/s/a.jpg")
        == "https://ref.supabase.co/storage/v1/object/public/images/t/s/a.jpg"
    )


async def test_supabase_storage_reports_a_refusal_without_leaking_the_key() -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "nope"})

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    for handler in (refuse, unreachable):
        storage = SupabaseStorage(
            supabase_url="https://ref.supabase.co",
            service_key="service-key",
            bucket="images",
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(StorageError) as error:
            await storage.save("t/s/a.jpg", JPEG, "image/jpeg")
        assert "service-key" not in str(error.value)


def test_the_backend_is_chosen_by_settings() -> None:
    base = {"database_url": "postgresql+asyncpg://u:p@localhost/db"}

    local = build_storage(Settings.model_validate(base | {"media_backend": "local"}))
    supabase = build_storage(
        Settings.model_validate(
            base
            | {
                "media_backend": "supabase",
                "supabase_url": "https://ref.supabase.co",
                "supabase_service_key": "k",
                "media_public_base_url": "https://cdn.example.com/img",
            }
        )
    )

    assert isinstance(local, LocalStorage)
    assert isinstance(supabase, SupabaseStorage)
    assert supabase.public_url("a.jpg") == "https://cdn.example.com/img/a.jpg"
    with pytest.raises(RuntimeError, match="SUPABASE_URL"):
        build_storage(Settings.model_validate(base | {"media_backend": "supabase"}))


def test_production_refuses_to_keep_images_on_local_disk() -> None:
    values = {
        "database_url": "postgresql+asyncpg://u:p@localhost/db",
        "environment": "production",
        "auth_jwks_url": "https://ref.supabase.co/auth/v1/.well-known/jwks.json",
        "auth_issuer": "https://ref.supabase.co/auth/v1",
        "tasks_token": "t" * 44,
        "fingerprint_secret": "f" * 44,
    }

    with pytest.raises(ValueError, match="MEDIA_BACKEND=local"):
        Settings.model_validate(values)
    assert Settings.model_validate(values | {"media_backend": "supabase"}).media_backend == (
        "supabase"
    )
