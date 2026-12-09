"""Placing, reading, cancelling and expiring orders; stock; the state machine."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.ids import uuid7
from app.modules.catalogue.models import Item
from app.modules.orders import service, state
from app.modules.orders.models import (
    Actor,
    Fulfillment,
    Order,
    OrderEvent,
    OrderStatus,
    PaymentStatus,
)
from app.modules.payments.gateway import get_payment_gateway
from app.modules.tenancy.models import StoreSettings
from tests.conftest import as_user
from tests.helpers import Shop, add_item, add_store, as_agent, make_agent_key, make_shop
from tests.test_storefront import HOME

CUSTOMER = "asha"
ME = as_user(CUSTOMER)
S = OrderStatus


def key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())}


def cart(*lines: tuple[Item, str | int], **extra: Any) -> dict[str, Any]:
    return {
        "items": [{"item_id": str(item.id), "qty": str(qty)} for item, qty in lines],
        "fulfillment": "pickup",
        "payment_method": "cod",
    } | extra


async def place(api: AsyncClient, shop: Shop, body: dict[str, Any], who: str = CUSTOMER) -> Any:
    return await api.post(f"{shop.public}/orders", json=body, headers=as_user(who) | key())


async def placed(api: AsyncClient, shop: Shop, body: dict[str, Any], who: str = CUSTOMER) -> Any:
    response = await place(api, shop, body, who)
    assert response.status_code == 201, response.text
    return response.json()


async def set_rules(session: AsyncSession, shop: Shop, **values: Any) -> None:
    session.add(StoreSettings(store_id=shop.store_id, tenant_id=shop.tenant_id, **values))
    await session.flush()


async def reserved(session: AsyncSession, item: Item) -> Decimal:
    await session.refresh(item)
    return item.reserved


async def order_row(session: AsyncSession, order_id: str) -> Order:
    order = await session.get(Order, UUID(order_id), populate_existing=True)
    assert order is not None
    return order


async def an_address(api: AsyncClient, who: str = CUSTOMER, **change: Any) -> str:
    response = await api.post("/v1/me/addresses", json=HOME | change, headers=as_user(who))
    assert response.status_code == 201, response.text
    return response.json()["id"]


# --- placing an order -------------------------------------------------------


async def test_a_customer_places_a_cash_order_for_pickup(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(
        db_session, shop, "Tata Salt", price_paise=2700, mrp_paise=2800, unit="1 kg"
    )
    oil = await add_item(db_session, shop, "Fortune Oil", price_paise=14900, mrp_paise=17500)

    order = await placed(api, shop, cart((salt, 2), (oil, 1), notes="  Call on arrival  "))

    assert order["order_no"] == 1001
    assert (order["status"], order["payment_status"]) == ("placed", "pending")
    assert (order["subtotal_paise"], order["delivery_fee_paise"], order["total_paise"]) == (
        20300,
        0,
        20300,
    )
    assert order["notes"] == "Call on arrival"
    assert order["address"] is None
    assert order["payment_expires_at"] is None
    assert order["items"] == [
        {
            "item_id": str(oil.id),
            "name": "Fortune Oil",
            "unit": None,
            "price_paise": 14900,
            "mrp_paise": 17500,
            "qty": "1.000",
            "line_total_paise": 14900,
        },
        {
            "item_id": str(salt.id),
            "name": "Tata Salt",
            "unit": "1 kg",
            "price_paise": 2700,
            "mrp_paise": 2800,
            "qty": "2.000",
            "line_total_paise": 5400,
        },
    ]


async def test_prices_come_from_the_server_whatever_the_client_sends(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", price_paise=2700)
    body = cart((salt, 1))
    body["items"][0] |= {"price_paise": 1, "line_total_paise": 1}
    body |= {"total_paise": 1, "subtotal_paise": 1, "status": "completed", "user_id": str(uuid7())}

    order = await placed(api, shop, body)

    assert (order["total_paise"], order["status"]) == (2700, "placed")


async def test_an_order_keeps_its_own_copy_of_prices_and_address(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", price_paise=2700)
    address_id = await an_address(api)
    order = await placed(api, shop, cart((salt, 1), fulfillment="delivery", address_id=address_id))

    await db_session.execute(
        update(Item).where(Item.id == salt.id).values(price_paise=9900, name="Renamed")
    )
    await api.delete(f"/v1/me/addresses/{address_id}", headers=ME)

    again = (await api.get(f"/v1/orders/{order['id']}", headers=ME)).json()
    assert again["items"][0]["name"] == "Tata Salt"
    assert again["total_paise"] == 2700
    assert again["address"]["line1"] == "12 Station Road"
    assert (again["customer_name"], again["customer_phone"]) == ("Asha Patel", "9876543210")
    assert "id" not in again["address"]


async def test_quantities_by_weight_round_to_the_nearest_paisa(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    rice = await add_item(db_session, shop, "Loose Rice", price_paise=3333, stock=50)
    sugar = await add_item(db_session, shop, "Loose Sugar", price_paise=4500, stock=50)

    order = await placed(api, shop, cart((rice, "2.5"), (sugar, "0.333")))

    # 33.33 x 2.5 = 83.325 -> 83.33; 45.00 x 0.333 = 14.985 -> 14.99
    assert [line["line_total_paise"] for line in order["items"]] == [8333, 1499]
    assert order["total_paise"] == 9832


async def test_the_same_item_twice_in_a_cart_is_one_line(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)

    order = await placed(api, shop, cart((salt, 2), (salt, 3)))
    too_many = await place(api, shop, cart((salt, 1)))

    assert [(line["qty"], line["line_total_paise"]) for line in order["items"]] == [("5.000", 5000)]
    assert too_many.json()["code"] == "order.out_of_stock"


async def test_order_numbers_count_up_per_store(api: AsyncClient, db_session: AsyncSession) -> None:
    main = await make_shop(db_session, "sat-mart")
    branch = await add_store(db_session, main, "sat-mart-branch")
    other = await make_shop(db_session, "other-shop")
    items = {
        shop.store_id: await add_item(db_session, shop, "Salt", stock=50)
        for shop in (main, branch, other)
    }

    async def number(shop: Shop) -> int:
        return (await placed(api, shop, cart((items[shop.store_id], 1))))["order_no"]

    assert [await number(main), await number(main), await number(branch)] == [1001, 1002, 1001]
    assert [await number(other), await number(main)] == [1001, 1003]


async def test_delivery_charges_a_fee_unless_the_order_is_large_enough(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await set_rules(db_session, shop, delivery_fee_paise=2000, free_delivery_above_paise=50000)
    item = await add_item(db_session, shop, "Ghee", price_paise=25000, stock=50)
    address_id = await an_address(api)

    async def totals(qty: int, fulfillment: str) -> tuple[int, int]:
        order = await placed(
            api, shop, cart((item, qty), fulfillment=fulfillment, address_id=address_id)
        )
        return order["delivery_fee_paise"], order["total_paise"]

    assert await totals(1, "delivery") == (2000, 27000)
    assert await totals(2, "delivery") == (0, 50000)
    assert await totals(1, "pickup") == (0, 25000)


async def test_placing_an_order_needs_a_login(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt")

    response = await api.post(f"{shop.public}/orders", json=cart((salt, 1)), headers=key())

    assert response.status_code == 401
    assert await reserved(db_session, salt) == 0


# --- refusals ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("rules", "change", "code"),
    [
        ({"is_open": False}, {}, "store.closed"),
        ({"pickup_enabled": False}, {}, "order.pickup_unavailable"),
        ({"delivery_enabled": False}, {"fulfillment": "delivery"}, "order.delivery_unavailable"),
        ({"cod_enabled": False}, {}, "order.cod_unavailable"),
        (
            {"online_payment_enabled": False},
            {"payment_method": "online"},
            "order.online_unavailable",
        ),
        ({"min_order_paise": 10000}, {}, "order.below_minimum"),
        ({}, {"expected_total_paise": 999}, "order.price_changed"),
    ],
)
async def test_an_order_the_store_does_not_accept_is_refused(
    api: AsyncClient,
    db_session: AsyncSession,
    rules: dict[str, Any],
    change: dict[str, Any],
    code: str,
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await set_rules(db_session, shop, **rules)
    salt = await add_item(db_session, shop, "Tata Salt")
    address_id = await an_address(api)

    response = await place(api, shop, cart((salt, 1), address_id=address_id) | change)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == code
    assert await reserved(db_session, salt) == 0
    assert list(await db_session.scalars(select(Order))) == []


async def test_the_expected_total_is_accepted_when_it_matches(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", price_paise=2700)

    response = await place(api, shop, cart((salt, 2), expected_total_paise=5400))
    changed = await place(api, shop, cart((salt, 2), expected_total_paise=5000))

    assert response.status_code == 201
    assert (changed.json()["code"], changed.json()["total_paise"]) == ("order.price_changed", 5400)


async def test_online_orders_are_refused_when_payments_are_not_set_up(
    app: FastAPI, api: AsyncClient, db_session: AsyncSession
) -> None:
    app.dependency_overrides[get_payment_gateway] = lambda: None
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt")

    online = await place(api, shop, cart((salt, 1), payment_method="online"))
    cash = await place(api, shop, cart((salt, 1)))

    assert online.json()["code"] == "order.online_unavailable"
    assert cash.status_code == 201


async def test_delivery_needs_one_of_the_customers_own_addresses(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await set_rules(db_session, shop, delivery_pincodes=["388001"])
    salt = await add_item(db_session, shop, "Tata Salt")
    someone_elses = await an_address(api, who="someone-else")
    far_away = await an_address(api, pincode="400001")

    async def code(address_id: str | None) -> tuple[int, str]:
        body = cart((salt, 1), fulfillment="delivery") | (
            {"address_id": address_id} if address_id else {}
        )
        response = await place(api, shop, body)
        return response.status_code, response.json()["code"]

    assert await code(None) == (422, "order.address_required")
    assert await code(str(uuid7())) == (422, "order.address_required")
    assert await code(someone_elses) == (422, "order.address_required")
    assert await code(far_away) == (409, "order.pincode_not_served")
    assert await reserved(db_session, salt) == 0


async def test_an_item_that_is_not_on_sale_cannot_be_ordered(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    branch = await add_store(db_session, shop, "sat-mart-branch")
    good = await add_item(db_session, shop, "Good")
    unavailable = [
        await add_item(db_session, shop, "Hidden", is_active=False),
        await add_item(db_session, shop, "Gone", discontinued=True),
        await add_item(db_session, shop, "No price yet", price_paise=0, mrp_paise=0),
        await add_item(db_session, other, "Another shop's"),
        await add_item(db_session, branch, "Another outlet's"),
    ]

    for item in unavailable:
        response = await place(api, shop, cart((good, 1), (item, 1)))
        assert response.status_code == 409
        assert response.json()["code"] == "order.item_unavailable"
        assert response.json()["item_id"] == str(item.id)
    unknown = await place(
        api, shop, cart((good, 1)) | {"items": [{"item_id": str(uuid7()), "qty": 1}]}
    )
    assert unknown.json()["code"] == "order.item_unavailable"
    # Nothing of a refused order is kept.
    assert await reserved(db_session, good) == 0
    assert await reserved(db_session, unavailable[2]) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"items": []},
        {"items": [{"item_id": "x", "qty": 1}]},
        {"qty": "0"},
        {"qty": "-1"},
        {"qty": "1001"},
        {"qty": "1.0001"},
        {"fulfillment": "drone"},
        {"payment_method": "barter"},
        {"notes": "x" * 501},
    ],
)
async def test_a_malformed_order_is_refused(
    api: AsyncClient, db_session: AsyncSession, body: dict[str, Any]
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5000)
    request = cart((salt, body.pop("qty", 1))) | body

    response = await place(api, shop, request)

    assert response.status_code == 422
    assert response.json()["code"] == "request.invalid"


async def test_a_cart_has_at_most_a_hundred_lines(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    lines = [{"item_id": str(uuid7()), "qty": 1} for _ in range(101)]

    response = await place(
        api, shop, {"items": lines, "fulfillment": "pickup", "payment_method": "cod"}
    )

    assert response.status_code == 422


async def test_a_customer_cannot_flood_a_store_with_orders(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    salt = await add_item(db_session, shop, "Tata Salt", stock=100)
    theirs = await add_item(db_session, other, "Salt", stock=100)
    for _ in range(5):
        order = await placed(api, shop, cart((salt, 1)))
        # Cancelled, so the limit on open cash orders does not stop them first.
        await api.post(f"/v1/orders/{order['id']}/cancel", headers=as_user(CUSTOMER))

    sixth = await place(api, shop, cart((salt, 1)))

    assert sixth.status_code == 429
    assert sixth.json()["code"] == "order.too_many"
    assert await reserved(db_session, salt) == 0
    # The limit is per customer and per store.
    assert (await place(api, shop, cart((salt, 1)), who="bina")).status_code == 201
    assert (await place(api, other, cart((theirs, 1)))).status_code == 201


async def test_a_customer_has_few_open_cash_orders(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    """Cash orders hold stock with no time limit; they cannot be used to empty the shop."""
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=100)
    orders = [await placed(api, shop, cart((salt, 1))) for _ in range(service.MAX_OPEN_CASH_ORDERS)]

    refused = await place(api, shop, cart((salt, 1)))

    assert refused.status_code == 409
    assert refused.json()["code"] == "order.too_many_open"
    assert refused.json()["max_open"] == service.MAX_OPEN_CASH_ORDERS
    assert (await place(api, shop, cart((salt, 1)), who="bina")).status_code == 201
    # Once one is finished with, another can be placed.
    await api.post(f"/v1/orders/{orders[0]['id']}/cancel", headers=as_user(CUSTOMER))
    assert (await place(api, shop, cart((salt, 1)))).status_code == 201


async def test_one_order_takes_a_limited_quantity_of_an_item(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    rice = await add_item(db_session, shop, "Rice", stock=500)
    limit = int(service.MAX_LINE_QTY)

    refused = await place(api, shop, cart((rice, limit + 1)))
    # Two lines of the same item count as one.
    split = await place(api, shop, cart((rice, limit), (rice, 1)))

    assert refused.status_code == 409
    assert refused.json()["code"] == "order.qty_limit"
    assert refused.json()["max_qty"] == str(limit)
    assert split.json()["code"] == "order.qty_limit"
    assert (await place(api, shop, cart((rice, limit)))).status_code == 201


# --- stock ------------------------------------------------------------------


async def test_placing_an_order_holds_its_stock(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)

    await placed(api, shop, cart((salt, 3)))
    too_many = await place(api, shop, cart((salt, 3)), who="bina")
    rest = await place(api, shop, cart((salt, 2)), who="bina")
    none_left = await place(api, shop, cart((salt, 1)), who="chetan")

    assert too_many.status_code == 409
    assert too_many.json()["code"] == "order.insufficient_stock"
    assert too_many.json()["available"] == "2"
    assert too_many.json()["title"] == "Only 2 left of Tata Salt"
    assert rest.status_code == 201
    assert none_left.json()["code"] == "order.out_of_stock"
    assert await reserved(db_session, salt) == 5
    # The billing software's own number is never changed by an order.
    assert salt.stock == 5
    listing = (await api.get(f"{shop.public}/items/{salt.id}")).json()
    assert listing["in_stock"] is False


async def test_a_sync_does_not_forget_stock_held_by_orders(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = as_agent(await make_agent_key(db_session, shop))
    row = {"external_id": "T1", "name": "Tata Salt", "price_paise": 2700, "stock": "5"}

    async def sync() -> None:
        run = (await api.post("/v1/agent/sync-runs", headers=agent)).json()["id"]
        sent = await api.post(
            f"/v1/agent/sync-runs/{run}/items", json={"items": [row]}, headers=agent
        )
        assert sent.status_code == 200
        await api.post(f"/v1/agent/sync-runs/{run}/complete", json={}, headers=agent)

    await sync()
    salt = await db_session.scalar(select(Item).where(Item.external_id == "T1"))
    assert salt is not None
    await placed(api, shop, cart((salt, 4)))

    # The billing software still says 5: the online order is not billed there yet.
    await sync()

    assert await reserved(db_session, salt) == 4
    response = await place(api, shop, cart((salt, 2)), who="bina")
    assert response.json()["code"] == "order.insufficient_stock"
    assert response.json()["available"] == "1"


# --- retries ----------------------------------------------------------------


async def test_a_retried_request_returns_the_same_order(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)
    headers = ME | {"Idempotency-Key": "checkout-7f3a9c21"}
    body = cart((salt, 2), notes="Ring the bell")

    first = await api.post(f"{shop.public}/orders", json=body, headers=headers)
    # The price changes and the stock runs out before the retry arrives.
    await db_session.execute(
        update(Item).where(Item.id == salt.id).values(price_paise=9900, stock=0)
    )
    retry = await api.post(f"{shop.public}/orders", json=body, headers=headers)

    assert (first.status_code, retry.status_code) == (201, 200)
    assert retry.json() == first.json()
    assert await reserved(db_session, salt) == 2
    assert len(list(await db_session.scalars(select(Order)))) == 1


async def test_a_key_cannot_be_reused_for_a_different_order(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=50)
    headers = ME | {"Idempotency-Key": "checkout-7f3a9c21"}
    await api.post(f"{shop.public}/orders", json=cart((salt, 2)), headers=headers)

    different = await api.post(f"{shop.public}/orders", json=cart((salt, 3)), headers=headers)
    someone_else = await api.post(
        f"{shop.public}/orders",
        json=cart((salt, 3)),
        headers=as_user("bina") | {"Idempotency-Key": "checkout-7f3a9c21"},
    )

    assert different.status_code == 409
    assert different.json()["code"] == "order.idempotency_key_reused"
    # Keys belong to the customer who used them.
    assert someone_else.status_code == 201
    assert await reserved(db_session, salt) == 5


@pytest.mark.parametrize("value", [None, "", "short", "has spaces in it", "x" * 65, "naïve-key-1"])
async def test_a_request_without_a_usable_key_is_refused(
    api: AsyncClient, db_session: AsyncSession, value: str | None
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt")
    headers: dict[str, str | bytes] = dict(ME)
    if value is not None:
        # Sent as bytes so that a non-ASCII value reaches the API unchanged.
        headers["Idempotency-Key"] = value.encode()

    response = await api.post(
        f"{shop.public}/orders",
        json=cart((salt, 1)),
        headers=list(headers.items()),  # pyright: ignore[reportArgumentType]
    )

    assert response.status_code == 422
    assert await reserved(db_session, salt) == 0


# --- reading ----------------------------------------------------------------


async def test_a_customer_sees_only_their_own_orders(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    salt = await add_item(db_session, shop, "Tata Salt", stock=50)
    theirs = await add_item(db_session, other, "Salt", stock=50)
    mine = [await placed(api, shop, cart((salt, 1))) for _ in range(3)]
    elsewhere = await placed(api, other, cart((theirs, 1)))
    not_mine = await placed(api, shop, cart((salt, 1)), who="bina")

    everything = (await api.get("/v1/orders", headers=ME)).json()
    one_store = (
        await api.get("/v1/orders", params={"store_id": str(shop.store_id)}, headers=ME)
    ).json()
    page_one = (await api.get("/v1/orders", params={"limit": 3}, headers=ME)).json()
    page_two = (
        await api.get(
            "/v1/orders", params={"limit": 3, "cursor": page_one["next_cursor"]}, headers=ME
        )
    ).json()

    newest_first = [elsewhere["id"], *[o["id"] for o in reversed(mine)]]
    assert [o["id"] for o in everything["items"]] == newest_first
    assert [o["id"] for o in one_store["items"]] == newest_first[1:]
    assert [o["id"] for o in page_one["items"] + page_two["items"]] == newest_first
    assert page_two["next_cursor"] is None
    assert "items" not in everything["items"][0]

    for path in ("", "/cancel", "/payment"):
        method = api.get if path == "" else api.post
        response = await method(f"/v1/orders/{not_mine['id']}{path}", headers=ME)
        assert response.status_code == 404
        assert response.json()["code"] == "order.not_found"
    # The store's owner is not the customer; staff order screens come later.
    assert (
        await api.get(f"/v1/orders/{not_mine['id']}", headers=as_user(shop.owner))
    ).status_code == 404
    assert (await api.get("/v1/orders")).status_code == 401
    assert (await order_row(db_session, not_mine["id"])).status is S.PLACED


# --- cancelling -------------------------------------------------------------


async def test_a_customer_cancels_before_the_store_starts(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)
    order = await placed(api, shop, cart((salt, 5)))

    cancelled = await api.post(f"/v1/orders/{order['id']}/cancel", headers=ME)
    again = await api.post(f"/v1/orders/{order['id']}/cancel", headers=ME)

    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert again.status_code == 200
    assert await reserved(db_session, salt) == 0
    # The stock can be ordered again.
    assert (await place(api, shop, cart((salt, 5)), who="bina")).status_code == 201
    history = await db_session.scalars(
        select(OrderEvent).where(OrderEvent.order_id == UUID(order["id"])).order_by(OrderEvent.id)
    )
    assert [(e.from_status, e.to_status, e.actor) for e in history] == [
        (None, S.PLACED, Actor.CUSTOMER),
        (S.PLACED, S.CANCELLED, Actor.CUSTOMER),
    ]


@pytest.mark.parametrize(
    ("status", "payment_status", "code"),
    [
        (S.CONFIRMED, PaymentStatus.PENDING, "order.already_in_progress"),
        (S.OUT_FOR_DELIVERY, PaymentStatus.PENDING, "order.already_in_progress"),
        (S.COMPLETED, PaymentStatus.PAID, "order.already_in_progress"),
        (S.PLACED, PaymentStatus.PAID, "order.already_paid"),
    ],
)
async def test_a_customer_cannot_cancel_later_or_after_paying(
    api: AsyncClient,
    db_session: AsyncSession,
    status: OrderStatus,
    payment_status: PaymentStatus,
    code: str,
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)
    order = await placed(api, shop, cart((salt, 2)))
    await db_session.execute(
        update(Order)
        .where(Order.id == UUID(order["id"]))
        .values(status=status, payment_status=payment_status)
    )

    response = await api.post(f"/v1/orders/{order['id']}/cancel", headers=ME)

    assert response.status_code == 409
    assert response.json()["code"] == code
    assert (await order_row(db_session, order["id"])).status is status
    assert await reserved(db_session, salt) == 2


# --- the state machine ------------------------------------------------------

DELIVERY_PATH = [S.PLACED, S.CONFIRMED, S.PACKED, S.OUT_FOR_DELIVERY, S.COMPLETED]
PICKUP_PATH = [S.PLACED, S.CONFIRMED, S.PACKED, S.READY_FOR_PICKUP, S.COMPLETED]


def test_an_order_moves_forward_one_step_at_a_time() -> None:
    for path, fulfillment in (
        (DELIVERY_PATH, Fulfillment.DELIVERY),
        (PICKUP_PATH, Fulfillment.PICKUP),
    ):
        full = [S.PENDING_PAYMENT, *path]
        for current in full:
            for target in S:
                expected = (
                    full.index(target) == full.index(current) + 1 if target in full else False
                ) or (target is S.CANCELLED and current is not S.COMPLETED)
                assert state.allowed(current, target, fulfillment) is expected, (current, target)


def test_finished_orders_never_change() -> None:
    for final in (S.COMPLETED, S.CANCELLED):
        for target in S:
            for fulfillment in Fulfillment:
                assert not state.allowed(final, target, fulfillment)


def test_delivery_and_pickup_steps_do_not_mix() -> None:
    assert not state.allowed(S.PACKED, S.OUT_FOR_DELIVERY, Fulfillment.PICKUP)
    assert not state.allowed(S.PACKED, S.READY_FOR_PICKUP, Fulfillment.DELIVERY)
    with pytest.raises(AppError) as error:
        state.check(S.PLACED, S.COMPLETED, Fulfillment.PICKUP)
    assert (error.value.status, error.value.code) == (409, "order.invalid_transition")


async def test_completing_an_order_hands_its_stock_back_to_the_billing_software(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)
    order = await order_row(db_session, (await placed(api, shop, cart((salt, 2))))["id"])

    for target in PICKUP_PATH[1:-1]:
        await service.transition(db_session, order, target, actor=Actor.STAFF)
        assert await reserved(db_session, salt) == 2
    await service.transition(db_session, order, S.COMPLETED, actor=Actor.STAFF)

    assert await reserved(db_session, salt) == 0
    assert order.stock_reserved is False
    with pytest.raises(AppError):
        await service.transition(db_session, order, S.CANCELLED, actor=Actor.STAFF)
    assert await reserved(db_session, salt) == 0


async def test_cancelling_a_paid_order_marks_it_for_refund(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)
    order = await order_row(db_session, (await placed(api, shop, cart((salt, 2))))["id"])
    order.payment_status = PaymentStatus.PAID
    await service.transition(db_session, order, S.CONFIRMED, actor=Actor.STAFF)

    await service.transition(db_session, order, S.CANCELLED, actor=Actor.STAFF, note="No stock")

    assert order.payment_status is PaymentStatus.REFUND_PENDING
    assert await reserved(db_session, salt) == 0


# --- unpaid orders run out of time -----------------------------------------


async def test_an_online_order_waits_for_payment_for_a_limited_time(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await set_rules(db_session, shop, payment_window_minutes=30)
    salt = await add_item(db_session, shop, "Tata Salt", stock=5)
    before = datetime.now(UTC)

    order = await placed(api, shop, cart((salt, 2), payment_method="online"))

    assert (order["status"], order["payment_status"]) == ("pending_payment", "pending")
    expires = datetime.fromisoformat(order["payment_expires_at"])
    assert timedelta(minutes=29) < expires - before < timedelta(minutes=31)
    assert await reserved(db_session, salt) == 2


async def test_unpaid_orders_are_cancelled_when_their_time_runs_out(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=50)
    overdue = await placed(api, shop, cart((salt, 3), payment_method="online"))
    still_in_time = await placed(api, shop, cart((salt, 4), payment_method="online"))
    cash = await placed(api, shop, cart((salt, 5)))
    await db_session.execute(
        update(Order)
        .where(Order.id == UUID(overdue["id"]))
        .values(payment_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )

    first = await service.expire_unpaid_orders(db_session)
    second = await service.expire_unpaid_orders(db_session)

    assert (first, second) == (1, 0)
    assert (await order_row(db_session, overdue["id"])).status is S.CANCELLED
    assert (await order_row(db_session, still_in_time["id"])).status is S.PENDING_PAYMENT
    assert (await order_row(db_session, cash["id"])).status is S.PLACED
    assert await reserved(db_session, salt) == 9
    last = await db_session.scalar(
        select(OrderEvent)
        .where(OrderEvent.order_id == UUID(overdue["id"]))
        .order_by(OrderEvent.id.desc())
        .limit(1)
    )
    assert last is not None
    assert (last.actor, last.note) == (Actor.SYSTEM, "Not paid in time")
    # The customer sees it as cancelled, and can no longer pay for it.
    assert (await api.get(f"/v1/orders/{overdue['id']}", headers=ME)).json()[
        "status"
    ] == "cancelled"
    assert (await api.post(f"/v1/orders/{overdue['id']}/payment", headers=ME)).json()[
        "code"
    ] == "payment.order_closed"


async def test_the_expiry_job_is_reachable_only_with_the_tasks_token(
    app: FastAPI, api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    salt = await add_item(db_session, shop, "Tata Salt", stock=50)
    order = await placed(api, shop, cart((salt, 3), payment_method="online"))
    await db_session.execute(
        update(Order).values(payment_expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    url = "/internal/tasks/expire-orders"

    # No token configured: the endpoint does not exist, whatever is sent.
    assert (await api.post(url)).status_code == 404
    assert (await api.post(url, headers={"Authorization": "Bearer "})).status_code == 404
    assert (await api.post(url, headers=ME)).status_code == 404

    base = get_settings().model_dump()
    app.dependency_overrides[get_settings] = lambda: Settings.model_validate(
        base | {"tasks_token": "scheduler-token"}
    )
    assert (await api.post(url)).status_code == 404
    assert (await api.post(url, headers={"Authorization": "Bearer wrong"})).status_code == 404
    assert (await order_row(db_session, order["id"])).status is S.PENDING_PAYMENT

    done = await api.post(url, headers={"Authorization": "Bearer scheduler-token"})

    assert (done.status_code, done.json()) == (200, {"expired": 1})
    assert await reserved(db_session, salt) == 0


def test_the_api_description_declares_both_answers_to_placing_an_order() -> None:
    """A generated client refuses any status the description does not list."""
    from app.main import create_app

    post = create_app().openapi()["paths"]["/v1/stores/{store_id}/orders"]["post"]

    assert set(post["responses"]) >= {"200", "201"}
    for status in ("200", "201"):
        schema = post["responses"][status]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/OrderOut"}
