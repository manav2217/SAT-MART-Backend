"""Orders as staff see and move them, refunds, cash, and the delivery screen."""

from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import Item
from app.modules.orders.models import Actor, Order, OrderEvent, OrderStatus, PaymentStatus
from app.modules.tenancy.permissions import Role
from tests.conftest import FakeRazorpay, as_user
from tests.helpers import Shop, add_item, add_member, add_store, make_shop
from tests.test_orders import an_address, cart, order_row, placed, reserved
from tests.test_payments import captured, deliver, opened

S = OrderStatus
STAFF, MANAGER, RIDER = "sita", "meena", "ravi"


async def a_shop(session: AsyncSession, slug: str = "sat-mart") -> tuple[Shop, Item]:
    shop = await make_shop(session, slug)
    await add_member(session, shop, f"{STAFF}-{slug}", Role.STAFF)
    await add_member(session, shop, f"{MANAGER}-{slug}", Role.MANAGER)
    await add_member(session, shop, f"{RIDER}-{slug}", Role.DELIVERY)
    return shop, await add_item(session, shop, "Tata Salt", price_paise=2700, stock=50)


def who(name: str, slug: str = "sat-mart") -> dict[str, str]:
    return as_user(f"{name}-{slug}")


async def move(
    api: AsyncClient, shop: Shop, order_id: str, status: str, headers: dict[str, str] | None = None
) -> Any:
    return await api.post(
        f"{shop.admin}/orders/{order_id}/status",
        json={"status": status},
        headers=headers or as_user(shop.owner),
    )


async def walk(api: AsyncClient, shop: Shop, order_id: str, *statuses: str) -> None:
    for status in statuses:
        response = await move(api, shop, order_id, status)
        assert response.status_code == 200, response.text


async def delivery_order(api: AsyncClient, shop: Shop, item: Item, customer: str = "asha") -> Any:
    address = await an_address(api, customer)
    return await placed(
        api, shop, cart((item, 2), fulfillment="delivery", address_id=address), customer
    )


async def paid_online_order(
    api: AsyncClient, shop: Shop, item: Item, razorpay: FakeRazorpay
) -> dict[str, Any]:
    order = await placed(api, shop, cart((item, 2), payment_method="online"))
    provider_order_id = await opened(api, order["id"])
    assert (await deliver(api, razorpay, captured(provider_order_id))).status_code == 200
    return order


async def history(session: AsyncSession, order_id: str) -> list[OrderEvent]:
    rows = await session.scalars(
        select(OrderEvent).where(OrderEvent.order_id == order_id).order_by(OrderEvent.id)
    )
    return list(rows)


# --- reading ----------------------------------------------------------------


async def test_staff_see_the_stores_orders_newest_first(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    first = await placed(api, shop, cart((salt, 1)), "asha")
    second = await delivery_order(api, shop, salt, "bina")
    unpaid = await placed(api, shop, cart((salt, 1), payment_method="online"), "chitra")

    response = await api.get(f"{shop.admin}/orders", headers=who(STAFF))

    assert response.status_code == 200
    body = response.json()
    # The order nobody has paid for yet is not the store's business.
    assert [row["id"] for row in body["items"]] == [second["id"], first["id"]]
    assert body["next_cursor"] is None
    assert body["items"][0] | {"created_at": None} == {
        "id": second["id"],
        "store_id": str(shop.store_id),
        "order_no": 1002,
        "status": "placed",
        "fulfillment": "delivery",
        "payment_method": "cod",
        "payment_status": "pending",
        "total_paise": 5400,
        "customer_name": "Asha Patel",
        "customer_phone": "9876543210",
        "created_at": None,
    }

    async def ids(query: str) -> list[str]:
        found = await api.get(f"{shop.admin}/orders?{query}", headers=who(STAFF))
        assert found.status_code == 200, found.text
        return [row["id"] for row in found.json()["items"]]

    assert await ids("status=pending_payment") == [unpaid["id"]]
    assert await ids("status=pending_payment&status=placed") == [
        unpaid["id"],
        second["id"],
        first["id"],
    ]
    assert await ids("status=confirmed") == []
    assert await ids("fulfillment=pickup") == [first["id"]]
    assert await ids("payment_status=paid") == []
    assert await ids("q=1002") == [second["id"]]
    assert await ids("q=%231001") == [first["id"]]
    assert await ids("q=98765") == [second["id"]]
    assert await ids("q=asha pat") == [second["id"]]
    assert await ids("q=nobody") == []
    assert await ids("q=100%25") == []


async def test_the_order_list_comes_in_pages(api: AsyncClient, db_session: AsyncSession) -> None:
    shop, salt = await a_shop(db_session)
    orders = [(await placed(api, shop, cart((salt, 1)), f"customer-{n}"))["id"] for n in range(5)]

    first = (await api.get(f"{shop.admin}/orders?limit=2", headers=who(STAFF))).json()
    second = (
        await api.get(
            f"{shop.admin}/orders?limit=2&cursor={first['next_cursor']}", headers=who(STAFF)
        )
    ).json()
    last = (
        await api.get(
            f"{shop.admin}/orders?limit=2&cursor={second['next_cursor']}", headers=who(STAFF)
        )
    ).json()

    seen = [row["id"] for page in (first, second, last) for row in page["items"]]
    assert seen == orders[::-1]
    assert last["next_cursor"] is None
    assert (await api.get(f"{shop.admin}/orders?limit=101", headers=who(STAFF))).status_code == 422


async def test_an_order_shows_its_lines_and_its_history(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 2), notes="Ring the bell"))
    await walk(api, shop, order["id"], "confirmed")

    response = await api.get(f"{shop.admin}/orders/{order['id']}", headers=who(STAFF))

    assert response.status_code == 200
    body = response.json()
    assert body["notes"] == "Ring the bell"
    assert [(line["name"], line["qty"], line["line_total_paise"]) for line in body["items"]] == [
        ("Tata Salt", "2.000", 5400)
    ]
    assert [
        (event["from_status"], event["to_status"], event["actor"]) for event in body["history"]
    ] == [(None, "placed", "customer"), ("placed", "confirmed", "staff")]
    assert body["history"][1]["actor_user_id"] is not None


async def test_staff_only_reach_orders_of_their_own_store(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    other, sugar = await a_shop(db_session, "other-mart")
    outlet = await add_store(db_session, other, "other-mart-two")
    rice = await add_item(db_session, outlet, "Rice")
    mine = await placed(api, shop, cart((salt, 1)), "asha")
    theirs = await placed(api, other, cart((sugar, 1)), "bina")
    at_outlet = await placed(api, outlet, cart((rice, 1)), "chitra")
    staff = who(STAFF)

    listed = (await api.get(f"{shop.admin}/orders", headers=staff)).json()["items"]
    assert [row["id"] for row in listed] == [mine["id"]]
    # Asking another store for its orders: there is no such store, for this person.
    assert (await api.get(f"{other.admin}/orders", headers=staff)).status_code == 404
    for foreign in (theirs, at_outlet):
        url = f"{shop.admin}/orders/{foreign['id']}"
        assert (await api.get(url, headers=staff)).status_code == 404
        assert (await move(api, shop, foreign["id"], "confirmed", staff)).status_code == 404
        assert (await api.post(f"{url}/payment-received", headers=staff)).status_code == 404
        assert (await api.post(f"{url}/refunded", headers=as_user(shop.owner))).status_code == 404
        assert (await order_row(db_session, foreign["id"])).status is S.PLACED

    # The owner of two outlets sees each outlet's orders separately.
    owner = as_user(other.owner)
    assert [
        row["id"] for row in (await api.get(f"{other.admin}/orders", headers=owner)).json()["items"]
    ] == [theirs["id"]]
    assert (
        await api.get(f"{other.admin}/orders/{at_outlet['id']}", headers=owner)
    ).status_code == 404
    assert (
        await api.get(f"{outlet.admin}/orders/{at_outlet['id']}", headers=owner)
    ).status_code == 200


async def test_who_may_do_what_with_orders(api: AsyncClient, db_session: AsyncSession) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 1)))
    url = f"{shop.admin}/orders"

    assert (await api.get(url)).status_code == 401
    # A customer is not staff anywhere: the admin side of the store does not exist for them.
    assert (await api.get(url, headers=as_user("asha"))).status_code == 404
    rider = who(RIDER)
    assert (await api.get(url, headers=rider)).status_code == 403
    assert (await api.get(f"{url}/{order['id']}", headers=rider)).status_code == 403
    assert (await move(api, shop, order["id"], "confirmed", rider)).status_code == 403
    assert (
        await api.post(f"{url}/{order['id']}/payment-received", headers=rider)
    ).status_code == 403
    assert (await order_row(db_session, order["id"])).status is S.PLACED
    for refunder, expected in ((STAFF, 403), (RIDER, 403), (MANAGER, 409)):
        answer = await api.post(f"{url}/{order['id']}/refunded", headers=who(refunder))
        assert answer.status_code == expected, refunder


# --- moving an order --------------------------------------------------------


async def test_staff_take_a_pickup_order_from_placed_to_collected(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 3)))
    assert await reserved(db_session, salt) == 3

    for status in ("confirmed", "packed", "ready_for_pickup"):
        response = await move(api, shop, order["id"], status, who(STAFF))
        assert (response.status_code, response.json()["status"]) == (200, status)
        assert await reserved(db_session, salt) == 3
    done = await move(api, shop, order["id"], "completed", who(STAFF))

    assert done.json()["status"] == "completed"
    # The goods have left the shelf: the billing software's stock is the truth again.
    assert await reserved(db_session, salt) == 0
    events = await history(db_session, order["id"])
    assert [event.to_status for event in events] == [
        S.PLACED,
        S.CONFIRMED,
        S.PACKED,
        S.READY_FOR_PICKUP,
        S.COMPLETED,
    ]
    assert {event.actor for event in events[1:]} == {Actor.STAFF}
    # Completing a cash order does not by itself say the cash was taken.
    assert done.json()["payment_status"] == "pending"


async def test_an_order_cannot_skip_steps_or_take_the_wrong_road(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 1)))

    for status in ("packed", "completed", "pending_payment", "ready_for_pickup"):
        refused = await move(api, shop, order["id"], status)
        assert (refused.status_code, refused.json()["code"]) == (409, "order.invalid_transition")
    await walk(api, shop, order["id"], "confirmed", "packed")
    # A pickup order does not go out for delivery.
    assert (await move(api, shop, order["id"], "out_for_delivery")).status_code == 409
    assert (await move(api, shop, order["id"], "frozen")).status_code == 422
    await walk(api, shop, order["id"], "ready_for_pickup", "completed")
    assert (await move(api, shop, order["id"], "cancelled")).status_code == 409
    assert (await order_row(db_session, order["id"])).status is S.COMPLETED


async def test_asking_for_the_status_an_order_already_has_changes_nothing(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 1)))

    first = await move(api, shop, order["id"], "confirmed")
    again = await move(api, shop, order["id"], "confirmed")

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json()["status"] == "confirmed"
    assert len(await history(db_session, order["id"])) == 2


async def test_an_unpaid_online_order_can_only_be_cancelled(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 2), payment_method="online"))

    for status in ("placed", "confirmed"):
        refused = await move(api, shop, order["id"], status)
        assert (refused.status_code, refused.json()["code"]) == (409, "order.awaiting_payment")
    assert (await order_row(db_session, order["id"])).status is S.PENDING_PAYMENT
    cancelled = await move(api, shop, order["id"], "cancelled")

    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["payment_status"] == "pending"
    assert await reserved(db_session, salt) == 0


async def test_cancelling_frees_the_stock_and_keeps_the_reason(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 4)))
    await walk(api, shop, order["id"], "confirmed", "packed")

    response = await api.post(
        f"{shop.admin}/orders/{order['id']}/status",
        json={"status": "cancelled", "note": "  Customer did not answer  "},
        headers=who(STAFF),
    )

    assert response.status_code == 200
    assert response.json()["history"][-1]["note"] == "Customer did not answer"
    assert await reserved(db_session, salt) == 0
    too_long = await api.post(
        f"{shop.admin}/orders/{order['id']}/status",
        json={"status": "cancelled", "note": "x" * 301},
        headers=who(STAFF),
    )
    assert too_long.status_code == 422


# --- money ------------------------------------------------------------------


async def test_cancelling_a_paid_order_makes_a_refund_due(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    order = await paid_online_order(api, shop, salt, razorpay)
    url = f"{shop.admin}/orders/{order['id']}/refunded"

    # Nothing to refund while the order stands.
    early = await api.post(url, headers=who(MANAGER))
    assert (early.status_code, early.json()["code"]) == (409, "order.no_refund_due")
    cancelled = await move(api, shop, order["id"], "cancelled", who(STAFF))
    assert cancelled.json()["payment_status"] == "refund_pending"

    assert (await api.post(url, headers=who(STAFF))).status_code == 403
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.REFUND_PENDING
    done = await api.post(url, headers=who(MANAGER))
    again = await api.post(url, headers=as_user(shop.owner))

    assert (done.status_code, again.status_code) == (200, 200)
    assert again.json()["payment_status"] == "refunded"
    assert [event["note"] for event in again.json()["history"]].count("Refund made") == 1
    assert again.json()["history"][-1]["from_status"] == "cancelled"
    assert again.json()["history"][-1]["to_status"] == "cancelled"


async def test_staff_record_cash_for_a_cash_order(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 1)))
    url = f"{shop.admin}/orders/{order['id']}/payment-received"

    first = await api.post(url, headers=who(STAFF))
    again = await api.post(url, headers=who(STAFF))

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json()["payment_status"] == "paid"
    assert again.json()["status"] == "placed"
    assert [event["note"] for event in again.json()["history"]] == [None, "Cash received"]
    # Cash was taken, then the order was cancelled: the customer is owed it back.
    cancelled = await move(api, shop, order["id"], "cancelled")
    assert cancelled.json()["payment_status"] == "refund_pending"

    unpaid = await placed(api, shop, cart((salt, 1)), "bina")
    await walk(api, shop, unpaid["id"], "cancelled")
    refused = await api.post(
        f"{shop.admin}/orders/{unpaid['id']}/payment-received", headers=who(STAFF)
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "order.no_payment_due")

    online = await placed(api, shop, cart((salt, 2), payment_method="online"), "chitra")
    refused = await api.post(
        f"{shop.admin}/orders/{online['id']}/payment-received", headers=who(STAFF)
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "order.not_cash")
    assert (await order_row(db_session, online["id"])).payment_status is PaymentStatus.PENDING


# --- the delivery screen ----------------------------------------------------


async def test_the_delivery_screen_shows_what_is_ready_to_go_out(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    other, sugar = await a_shop(db_session, "other-mart")
    waiting = await delivery_order(api, shop, salt, "asha")
    packed = await delivery_order(api, shop, salt, "bina")
    on_the_way = await delivery_order(api, shop, salt, "chitra")
    delivered = await delivery_order(api, shop, salt, "devi")
    long_ago = await delivery_order(api, shop, salt, "esha")
    pickup = await placed(api, shop, cart((salt, 1)), "fatima")
    elsewhere = await delivery_order(api, other, sugar, "gita")
    await walk(api, shop, packed["id"], "confirmed", "packed")
    await walk(api, shop, on_the_way["id"], "confirmed", "packed", "out_for_delivery")
    await walk(api, shop, delivered["id"], "confirmed", "packed", "out_for_delivery", "completed")
    await walk(api, shop, long_ago["id"], "confirmed", "packed", "out_for_delivery", "completed")
    await walk(api, shop, pickup["id"], "confirmed", "packed")
    await walk(api, other, elsewhere["id"], "confirmed", "packed")
    await walk(api, shop, waiting["id"], "confirmed")
    await db_session.execute(
        update(Order)
        .where(Order.id == long_ago["id"])
        .values(updated_at=datetime.now(UTC) - timedelta(hours=25))
    )

    response = await api.get(f"{shop.admin}/deliveries", headers=who(RIDER))

    assert response.status_code == 200
    # The one that has waited longest comes first.
    assert [row["id"] for row in response.json()] == [
        packed["id"],
        on_the_way["id"],
        delivered["id"],
    ]
    first = response.json()[0]
    assert first["address"]["line1"] == "12 Station Road"
    assert first["customer_phone"] == "9876543210"
    assert [line["name"] for line in first["items"]] == ["Tata Salt"]
    # Shop staff can use the screen too; other stores' riders and customers cannot.
    assert (await api.get(f"{shop.admin}/deliveries", headers=who(STAFF))).status_code == 200
    assert (
        await api.get(f"{shop.admin}/deliveries", headers=who(RIDER, "other-mart"))
    ).status_code == 404
    assert (await api.get(f"{shop.admin}/deliveries")).status_code == 401

    async def act(order: dict[str, Any], action: str = "out_for_delivery") -> int:
        answer = await api.post(
            f"{shop.admin}/deliveries/{order['id']}", json={"action": action}, headers=who(RIDER)
        )
        return answer.status_code

    # What is not on the screen cannot be acted on.
    for hidden in (waiting, long_ago, pickup, elsewhere):
        before = (await order_row(db_session, hidden["id"])).status
        assert await act(hidden) == 404
        assert await act(hidden, "delivered") == 404
        assert await act(hidden, "cash_received") == 404
        assert (await order_row(db_session, hidden["id"])).status is before


async def test_a_delivery_person_takes_an_order_out_and_hands_it_over(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await delivery_order(api, shop, salt)
    await walk(api, shop, order["id"], "confirmed", "packed")
    url = f"{shop.admin}/deliveries/{order['id']}"

    async def act(action: str) -> Any:
        return await api.post(url, json={"action": action}, headers=who(RIDER))

    # Not before it has left the shop.
    for too_early in ("delivered", "cash_received"):
        refused = await act(too_early)
        assert refused.status_code == 409, too_early
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.PENDING

    out = await act("out_for_delivery")
    out_again = await act("out_for_delivery")
    assert (out.status_code, out_again.json()["status"]) == (200, "out_for_delivery")
    assert await reserved(db_session, salt) == 2

    delivered = await act("delivered")
    delivered_again = await act("delivered")
    assert (delivered.status_code, delivered_again.json()["status"]) == (200, "completed")
    assert delivered.json()["payment_status"] == "pending"
    assert await reserved(db_session, salt) == 0

    # Cash can be recorded after handing over, and only once.
    paid = await act("cash_received")
    paid_again = await act("cash_received")
    assert (paid.status_code, paid_again.json()["payment_status"]) == (200, "paid")
    # Going backwards is refused.
    assert (await act("out_for_delivery")).status_code == 409
    assert (await act("dance")).status_code == 422

    events = await history(db_session, order["id"])
    assert [(event.to_status, event.note) for event in events[3:]] == [
        (S.OUT_FOR_DELIVERY, None),
        (S.COMPLETED, None),
        (S.COMPLETED, "Cash received"),
    ]
    assert {event.actor for event in events[3:]} == {Actor.STAFF}


async def test_a_delivery_person_cannot_take_cash_for_an_order_paid_online(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    address = await an_address(api)
    order = await placed(
        api,
        shop,
        cart((salt, 2), fulfillment="delivery", address_id=address, payment_method="online"),
    )
    await deliver(api, razorpay, captured(await opened(api, order["id"])))
    await walk(api, shop, order["id"], "confirmed", "packed", "out_for_delivery")

    answer = await api.post(
        f"{shop.admin}/deliveries/{order['id']}",
        json={"action": "cash_received"},
        headers=who(RIDER),
    )

    # Already paid: nothing to do, and nothing changes.
    assert (answer.status_code, answer.json()["payment_status"]) == (200, "paid")
    assert len(await history(db_session, order["id"])) == 5
