"""Error reports from the apps."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.modules.diagnostics import router as diagnostics
from app.modules.diagnostics.models import AppError
from app.modules.identity.models import User
from app.modules.notifications.models import DeviceApp
from tests.conftest import as_user
from tests.test_staff_orders import MANAGER, STAFF, a_shop, who

URL = "/v1/app-errors"


def report(**change: Any) -> dict[str, Any]:
    return {"app": "customer", "message": "Null check operator used on a null value"} | change


async def rows(session: AsyncSession) -> list[AppError]:
    return list(await session.scalars(select(AppError).order_by(AppError.id)))


async def test_an_app_reports_an_error_without_being_signed_in(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, _ = await a_shop(db_session)

    response = await api.post(
        URL,
        json=report(
            platform="android 14",
            app_version="1.4.0+22",
            location="CartScreen.build",
            store_id=str(shop.store_id),
        ),
    )

    assert (response.status_code, response.content) == (204, b"")
    [row] = await rows(db_session)
    assert (row.user_id, row.store_id, row.app) == (None, shop.store_id, DeviceApp.CUSTOMER)
    assert (row.platform, row.app_version, row.location) == (
        "android 14",
        "1.4.0+22",
        "CartScreen.build",
    )
    assert row.message == "Null check operator used on a null value"
    # A fingerprint, not the address.
    assert len(row.client_hash) == 32
    assert "127.0.0.1" not in row.client_hash


async def test_a_report_says_who_sent_it_when_they_are_signed_in(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await api.post(URL, json=report(app="dashboard"), headers=as_user("asha"))
    # An expired login must not stop the report.
    await api.post(URL, json=report(), headers=as_user("bad-token"))
    await api.post(URL, json=report(), headers={"Authorization": "Basic abc"})

    first, second, third = await rows(db_session)
    asha = await db_session.scalar(select(User.id).where(User.auth_subject == "asha"))
    assert (first.user_id, first.app) == (asha, DeviceApp.DASHBOARD)
    assert (second.user_id, third.user_id) == (None, None)


async def test_long_reports_are_cut_and_empty_ones_refused(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    sent = await api.post(
        URL,
        json=report(
            message="m" * 5000,
            platform="p" * 100,
            app_version="v" * 100,
            location="l" * 500,
            store_id=str(uuid4()),
        ),
    )

    assert sent.status_code == 204
    [row] = await rows(db_session)
    assert (len(row.message), len(row.platform or ""), len(row.app_version or "")) == (2000, 40, 40)
    assert len(row.location or "") == 200
    # A store that does not exist is left out, not an error.
    assert row.store_id is None
    for bad in (
        report(message=""),
        report(message="   "),
        report(message="m" * 20_001),
        report(app="toaster"),
        {"app": "customer"},
    ):
        assert (await api.post(URL, json=bad)).status_code == 422
    assert len(await rows(db_session)) == 1


async def test_a_person_cannot_flood_the_log(api: AsyncClient, db_session: AsyncSession) -> None:
    me = as_user("asha")
    for n in range(diagnostics.MAX_PER_USER):
        assert (
            await api.post(URL, json=report(message=f"error {n}"), headers=me)
        ).status_code == 204

    over = await api.post(URL, json=report(message="one too many"), headers=me)

    # Dropped without complaint.
    assert over.status_code == 204
    mine = await rows(db_session)
    assert len(mine) == diagnostics.MAX_PER_USER
    assert "one too many" not in {row.message for row in mine}
    # Someone else on the same network is not affected, and old reports do not count.
    assert (await api.post(URL, json=report(), headers=as_user("bina"))).status_code == 204
    assert len(await rows(db_session)) == diagnostics.MAX_PER_USER + 1
    mine[0].created_at = datetime.now(UTC) - timedelta(minutes=11)
    await db_session.flush()
    await api.post(URL, json=report(message="room again"), headers=me)
    assert "room again" in {row.message for row in await rows(db_session)}


async def test_one_address_cannot_flood_the_log_either(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await api.post(URL, json=report(message="first"))
    [first] = await rows(db_session)

    def filler(client_hash: str, count: int, age: timedelta = timedelta(0)) -> list[AppError]:
        return [
            AppError(
                client_hash=client_hash,
                app=DeviceApp.CUSTOMER,
                message="filler",
                created_at=datetime.now(UTC) - age,
            )
            for _ in range(count)
        ]

    # Other addresses and old reports from this one do not count against it.
    db_session.add_all(filler("f" * 32, diagnostics.MAX_PER_ADDRESS))
    db_session.add_all(filler(first.client_hash, 10, timedelta(minutes=11)))
    db_session.add_all(filler(first.client_hash, diagnostics.MAX_PER_ADDRESS - 2))
    await db_session.flush()

    await api.post(URL, json=report(message="last allowed"))
    await api.post(URL, json=report(message="too many"))
    await api.post(URL, json=report(message="too many"), headers=as_user("asha"))

    messages = {row.message for row in await rows(db_session)}
    assert "last allowed" in messages
    assert "too many" not in messages


async def test_the_owner_reads_the_errors_from_their_own_store(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, _ = await a_shop(db_session)
    other, _ = await a_shop(db_session, "other-mart")
    for n in range(3):
        await api.post(URL, json=report(message=f"ours {n}", store_id=str(shop.store_id)))
    await api.post(URL, json=report(message="theirs", store_id=str(other.store_id)))
    await api.post(URL, json=report(message="nobody's"))
    url = f"{shop.admin}/app-errors"

    page = (await api.get(f"{url}?limit=2", headers=as_user(shop.owner))).json()
    rest = (
        await api.get(f"{url}?cursor={page['next_cursor']}", headers=as_user(shop.owner))
    ).json()

    assert [row["message"] for row in page["items"]] == ["ours 2", "ours 1"]
    assert [row["message"] for row in rest["items"]] == ["ours 0"]
    assert rest["next_cursor"] is None
    assert "client_hash" not in page["items"][0]
    for name in (MANAGER, STAFF):
        assert (await api.get(url, headers=who(name))).status_code == 403
    assert (await api.get(url, headers=as_user(other.owner))).status_code == 404
    assert (await api.get(url)).status_code == 401


async def test_old_reports_are_deleted(
    app: FastAPI, api: AsyncClient, db_session: AsyncSession
) -> None:
    for message, days in (("fresh", 0), ("month old", 29), ("too old", 31)):
        db_session.add(
            AppError(
                client_hash="f" * 32,
                app=DeviceApp.CUSTOMER,
                message=message,
                created_at=datetime.now(UTC) - timedelta(days=days),
            )
        )
    await db_session.flush()
    base = get_settings().model_dump()
    app.dependency_overrides[get_settings] = lambda: Settings.model_validate(
        base | {"tasks_token": "scheduler-token"}
    )

    done = await api.post(
        "/internal/tasks/cleanup", headers={"Authorization": "Bearer scheduler-token"}
    )

    assert done.json() == {"app_errors": 1, "notifications": 0}
    assert [row.message for row in await rows(db_session)] == ["fresh", "month old"]
