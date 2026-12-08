"""The overview numbers."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.models import Order
from app.modules.sync.models import SyncRun, SyncStatus
from tests.conftest import FakeRazorpay, as_user
from tests.helpers import Shop, add_item, add_store
from tests.test_orders import cart, placed
from tests.test_staff_orders import (
    MANAGER,
    RIDER,
    STAFF,
    a_shop,
    move,
    paid_online_order,
    walk,
    who,
)


async def stats(api: AsyncClient, shop: Shop, query: str = "") -> dict[str, Any]:
    response = await api.get(f"{shop.admin}/stats{query}", headers=as_user(shop.owner))
    assert response.status_code == 200, response.text
    return response.json()


async def today(session: AsyncSession, zone: str = "Asia/Kolkata") -> date:
    return (await session.execute(select(func.date(func.timezone(zone, func.now()))))).scalar_one()


async def test_a_new_store_has_nothing_to_show(api: AsyncClient, db_session: AsyncSession) -> None:
    shop, _ = await a_shop(db_session)
    await db_session.execute(text("DELETE FROM app.items"))

    numbers = await stats(api, shop)

    day = await today(db_session)
    assert numbers == {
        "today_orders": 0,
        "today_revenue_paise": 0,
        "new_orders": 0,
        "open_orders": 0,
        "refunds_pending": 0,
        "total_items": 0,
        "low_stock_items": 0,
        "out_of_stock_items": 0,
        "customers": 0,
        "last_sync_at": None,
        "last_days": [
            {"day": str(day - timedelta(days=back)), "orders": 0, "revenue_paise": 0}
            for back in range(6, -1, -1)
        ],
        "top_items": [],
    }


async def test_orders_are_counted_once_the_store_has_them(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    other, sugar = await a_shop(db_session, "other-mart")
    oil = await add_item(db_session, shop, "Oil", price_paise=15000, stock=50)
    new = await placed(api, shop, cart((salt, 1)), "asha")
    confirmed = await placed(api, shop, cart((salt, 2), (oil, 1)), "asha")
    done = await placed(api, shop, cart((oil, 1)), "bina")
    cancelled = await placed(api, shop, cart((oil, 3)), "chitra")
    await placed(api, shop, cart((oil, 2), payment_method="online"), "devi")
    refund = await paid_online_order(api, shop, salt, razorpay)
    await placed(api, other, cart((sugar, 5)), "asha")
    await walk(api, shop, confirmed["id"], "confirmed")
    await walk(api, shop, done["id"], "confirmed", "packed", "ready_for_pickup", "completed")
    await move(api, shop, cancelled["id"], "cancelled")
    await move(api, shop, refund["id"], "cancelled")

    numbers = await stats(api, shop)

    # Counted: new (27), confirmed (54 + 150), done (150). Not: cancelled, unpaid.
    assert (numbers["today_orders"], numbers["today_revenue_paise"]) == (3, 38100)
    assert (numbers["new_orders"], numbers["open_orders"]) == (1, 2)
    assert numbers["refunds_pending"] == 1
    assert numbers["customers"] == 2
    assert numbers["last_days"][-1] == {
        "day": str(await today(db_session)),
        "orders": 3,
        "revenue_paise": 38100,
    }
    assert [day["orders"] for day in numbers["last_days"][:-1]] == [0] * 6
    assert numbers["top_items"] == [
        {"item_id": str(oil.id), "name": "Oil", "qty": "2.000", "revenue_paise": 30000},
        {"item_id": str(salt.id), "name": "Tata Salt", "qty": "3.000", "revenue_paise": 8100},
    ]
    assert new["status"] == "placed"
    # The other store has its own numbers.
    theirs = await stats(api, other)
    assert (theirs["today_orders"], theirs["today_revenue_paise"], theirs["customers"]) == (
        1,
        13500,
        1,
    )
    assert [row["name"] for row in theirs["top_items"]] == ["Tata Salt"]


async def test_a_day_is_the_stores_own_day_not_the_servers(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    late_yesterday = await placed(api, shop, cart((salt, 1)), "asha")
    early_today = await placed(api, shop, cart((salt, 2)), "bina")
    last_week = await placed(api, shop, cart((salt, 3)), "chitra")
    too_old = await placed(api, shop, cart((salt, 4)), "devi")
    ancient = await placed(api, shop, cart((salt, 5)), "esha")
    # Midnight in India is 18:30 the day before in UTC: these two orders are ten
    # minutes either side of it, on one UTC date but on two days for the store.
    midnight = "date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata'"
    for order, moment in (
        (late_yesterday, f"{midnight} - interval '10 minutes'"),
        (early_today, f"{midnight} + interval '10 minutes'"),
        (last_week, f"{midnight} - interval '6 days' + interval '1 hour'"),
        (too_old, f"{midnight} - interval '7 days' + interval '1 hour'"),
        (ancient, f"{midnight} - interval '31 days'"),
    ):
        await db_session.execute(
            update(Order).where(Order.id == order["id"]).values(created_at=text(moment))
        )

    numbers = await stats(api, shop)

    assert (numbers["today_orders"], numbers["today_revenue_paise"]) == (1, 5400)
    assert [(day["orders"], day["revenue_paise"]) for day in numbers["last_days"]] == [
        (1, 8100),
        (0, 0),
        (0, 0),
        (0, 0),
        (0, 0),
        (1, 2700),
        (1, 5400),
    ]
    # Best sellers look back thirty days, no further.
    assert numbers["top_items"][0]["qty"] == "10.000"
    assert numbers["customers"] == 5


async def test_stock_levels_count_what_can_still_be_sold(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    other, _ = await a_shop(db_session, "other-mart")
    await add_item(db_session, shop, "Plenty", stock=6)
    held = await add_item(db_session, shop, "Mostly held", stock=8)
    await add_item(db_session, shop, "Exactly five", stock=5)
    await add_item(db_session, shop, "Last one", stock=1)
    await add_item(db_session, shop, "None", stock=0)
    await add_item(db_session, shop, "Oversold", stock=-2)
    await add_item(db_session, shop, "Hidden", stock=0, is_active=False)
    await add_item(db_session, shop, "Gone", stock=0, discontinued=True)
    await add_item(db_session, other, "Elsewhere", stock=0)
    await placed(api, shop, cart((held, 4)))

    numbers = await stats(api, shop)

    # On sale: salt, plenty, mostly held, exactly five, last one, none, oversold.
    assert numbers["total_items"] == 7
    # Four of the eight are promised to an order, so four are left.
    assert numbers["low_stock_items"] == 3
    assert numbers["out_of_stock_items"] == 2
    assert (await stats(api, shop, "?low_stock_at=1"))["low_stock_items"] == 1
    assert (await stats(api, shop, "?low_stock_at=0"))["low_stock_items"] == 0
    assert (await stats(api, other))["out_of_stock_items"] == 1
    bad = await api.get(f"{shop.admin}/stats?low_stock_at=-1", headers=as_user(shop.owner))
    assert bad.status_code == 422
    assert salt.stock == 50


async def test_the_last_sync_is_the_last_one_that_worked(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, _ = await a_shop(db_session)
    other, _ = await a_shop(db_session, "other-mart")
    now = datetime.now(UTC).replace(microsecond=0)

    def run(owner: Shop, status: SyncStatus, hours_ago: int) -> SyncRun:
        return SyncRun(
            tenant_id=owner.tenant_id,
            store_id=owner.store_id,
            status=status,
            finished_at=now - timedelta(hours=hours_ago),
        )

    db_session.add_all(
        [
            run(shop, SyncStatus.OK, 9),
            run(shop, SyncStatus.OK, 5),
            run(shop, SyncStatus.ERROR, 2),
            run(other, SyncStatus.OK, 1),
        ]
    )
    await db_session.flush()

    numbers = await stats(api, shop)

    assert datetime.fromisoformat(numbers["last_sync_at"]) == now - timedelta(hours=5)


async def test_each_outlet_of_a_business_has_its_own_numbers(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    outlet = await add_store(db_session, shop, "sat-mart-two")
    rice = await add_item(db_session, outlet, "Rice", stock=3)
    await add_item(db_session, outlet, "Empty", stock=0)
    await placed(api, shop, cart((salt, 1)), "asha")
    await placed(api, outlet, cart((rice, 2)), "bina")
    await placed(api, outlet, cart((rice, 1)), "chitra")
    finished = datetime.now(UTC).replace(microsecond=0)
    db_session.add(
        SyncRun(
            tenant_id=outlet.tenant_id,
            store_id=outlet.store_id,
            status=SyncStatus.OK,
            finished_at=finished,
        )
    )
    await db_session.flush()

    main, second = await stats(api, shop), await stats(api, outlet)

    assert (main["today_orders"], main["today_revenue_paise"], main["customers"]) == (1, 2700, 1)
    assert (main["total_items"], main["low_stock_items"], main["out_of_stock_items"]) == (1, 0, 0)
    assert (main["last_sync_at"], [row["name"] for row in main["top_items"]]) == (
        None,
        ["Tata Salt"],
    )
    assert (second["today_orders"], second["today_revenue_paise"], second["customers"]) == (
        2,
        3000,
        2,
    )
    assert (second["total_items"], second["out_of_stock_items"]) == (2, 2)
    assert datetime.fromisoformat(second["last_sync_at"]) == finished


async def test_who_may_see_the_numbers(api: AsyncClient, db_session: AsyncSession) -> None:
    shop, _ = await a_shop(db_session)
    url = f"{shop.admin}/stats"

    assert (await api.get(url, headers=who(STAFF))).status_code == 200
    assert (await api.get(url, headers=who(MANAGER))).status_code == 200
    assert (await api.get(url, headers=who(RIDER))).status_code == 403
    assert (await api.get(url, headers=who(STAFF, "elsewhere"))).status_code == 404
    assert (await api.get(url)).status_code == 401
