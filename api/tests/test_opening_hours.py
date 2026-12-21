"""Opening hours: when the shop is open, and orders placed while it is closed."""

from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.shop import rules
from app.modules.shop.rules import ShopRules
from tests.conftest import as_user
from tests.helpers import add_item, make_shop
from tests.test_orders import cart, placed

IST = ZoneInfo("Asia/Kolkata")


def at(hour: int, minute: int = 0, day: int = 21) -> datetime:
    """A moment on 2026-12-`day` at this time in the shop's time zone."""
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


# --- the rules on their own -------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "inside"),
    [
        (at(9, 59), False),
        (at(10), True),
        (at(15, 30), True),
        (at(21, 59), True),
        (at(22), False),
        (at(23, 30), False),
    ],
)
def test_the_default_hours_are_ten_to_ten(moment: datetime, inside: bool) -> None:
    shop = ShopRules()

    assert shop.within_hours(moment) is inside
    assert shop.within_hours(moment.astimezone(UTC)) is inside


def test_hours_can_run_past_midnight() -> None:
    shop = ShopRules(opens_at=time(18), closes_at=time(2))

    assert shop.within_hours(at(23))
    assert shop.within_hours(at(1, 59))
    assert not shop.within_hours(at(2))
    assert not shop.within_hours(at(12))


def test_a_closed_shop_says_when_it_opens_next() -> None:
    shop = ShopRules()

    assert shop.next_opening(at(23)) == at(10, day=22)
    assert shop.next_opening(at(6)) == at(10)
    assert shop.next_opening(at(12)) is None
    assert not shop.open_now(at(23))
    assert shop.open_now(at(12))


def test_a_shop_switched_off_has_no_next_opening() -> None:
    shop = ShopRules(is_open=False)

    assert shop.next_opening(at(23)) is None
    assert not shop.open_now(at(12))


# --- through the API --------------------------------------------------------


def hours(inside: bool) -> dict[str, Any]:
    """Opening hours that put the present moment inside or outside them."""
    now = datetime.now(IST).replace(second=0, microsecond=0)
    if inside:
        opens, closes = now - timedelta(hours=1), now + timedelta(hours=1)
    else:
        opens, closes = now + timedelta(hours=1), now + timedelta(hours=2)
    return {"opens_at": opens.time(), "closes_at": closes.time()}


async def test_the_storefront_shows_the_hours_and_whether_it_is_open(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    await rules.update_rules(db_session, hours(inside=True))
    open_body = (await api.get(shop.public)).json()
    await rules.update_rules(db_session, hours(inside=False))
    closed_body = (await api.get(shop.public)).json()

    assert (open_body["open_now"], open_body["next_opening_at"]) == (True, None)
    assert closed_body["open_now"] is False
    opening = datetime.fromisoformat(closed_body["next_opening_at"])
    assert timedelta(minutes=59) < opening - datetime.now(UTC) <= timedelta(hours=1)
    assert closed_body["rules"]["opens_at"] == opening.astimezone(IST).time().isoformat()


async def test_the_owner_changes_the_hours(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    headers = as_user(shop.owner)

    changed = await api.patch(
        f"{shop.admin}/settings", json={"opens_at": "09:30", "closes_at": "21:00"}, headers=headers
    )
    same = await api.patch(f"{shop.admin}/settings", json={"closes_at": "09:30"}, headers=headers)

    assert changed.status_code == 200, changed.text
    assert (changed.json()["opens_at"], changed.json()["closes_at"]) == ("09:30:00", "21:00:00")
    assert same.status_code == 422
    assert same.json()["code"] == "shop.hours_empty"


async def test_an_order_placed_while_closed_waits_for_the_opening(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt")
    await rules.update_rules(db_session, hours(inside=False))

    order = await placed(api, shop, cart((salt, 1)))

    assert order["status"] == "placed"
    scheduled = datetime.fromisoformat(order["scheduled_for"])
    assert timedelta(minutes=59) < scheduled - datetime.now(UTC) <= timedelta(hours=1)
    staff_view = await api.get(f"{shop.admin}/orders/{order['id']}", headers=as_user(shop.owner))
    assert staff_view.json()["scheduled_for"] == order["scheduled_for"]


async def test_an_order_placed_while_open_is_not_scheduled(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt")
    await rules.update_rules(db_session, hours(inside=True))

    order = await placed(api, shop, cart((salt, 1)))

    assert order["scheduled_for"] is None
