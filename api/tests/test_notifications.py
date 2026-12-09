"""What gets announced, to whom, and how it reaches their devices."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.modules.notifications import delivery, kick, messages
from app.modules.notifications.messages import Message
from app.modules.notifications.models import DeviceToken, OutboxEvent, StaffNotice
from app.modules.notifications.push import (
    FcmSender,
    PushError,
    SendResult,
    build_sender,
    get_push_sender,
    target,
)
from app.modules.orders.models import Fulfillment, Order, OrderStatus, PaymentMethod, PaymentStatus
from app.modules.tenancy.permissions import Role
from tests.conftest import FakeRazorpay, as_user
from tests.helpers import Shop, add_item, add_member, add_store, make_shop
from tests.test_orders import ME, an_address, cart, placed
from tests.test_payments import captured, deliver, opened
from tests.test_staff_orders import (
    MANAGER,
    RIDER,
    STAFF,
    a_shop,
    delivery_order,
    move,
    paid_online_order,
    walk,
    who,
)

S = OrderStatus


class FakeSender:
    """Records what would have been pushed."""

    def __init__(self) -> None:
        self.sent: list[tuple[list[str], Message, str | None]] = []
        self.dead: set[str] = set()
        self.failing: set[str] = set()
        self.down = False

    async def send(
        self, tokens: list[str], message: Message, *, link: str | None = None
    ) -> list[SendResult]:
        if self.down:
            raise PushError("push service not reachable")
        self.sent.append((sorted(tokens), message, link))
        return [
            SendResult(
                token,
                ok=token not in self.dead | self.failing,
                dead=token in self.dead,
                error="nope" if token in self.dead | self.failing else None,
            )
            for token in tokens
        ]

    def titles_for(self, token: str) -> list[str]:
        return [message.title for tokens, message, _ in self.sent if token in tokens]


def device(name: str) -> str:
    return f"device-token-of-{name}-{'x' * 20}"


async def register(api: AsyncClient, subject: str, app: str = "customer", **extra: Any) -> Any:
    return await api.put(
        "/v1/me/devices",
        json={"token": device(subject), "app": app} | extra,
        headers=as_user(subject),
    )


async def notices(session: AsyncSession) -> list[StaffNotice]:
    return list(await session.scalars(select(StaffNotice).order_by(StaffNotice.id)))


async def queue(session: AsyncSession) -> list[OutboxEvent]:
    rows = list(await session.scalars(select(OutboxEvent).order_by(OutboxEvent.id)))
    for row in rows:
        await session.refresh(row)
    return rows


async def everyone_registers(api: AsyncClient, shop: Shop, slug: str = "sat-mart") -> None:
    for subject in (shop.owner, f"{STAFF}-{slug}", f"{MANAGER}-{slug}", f"{RIDER}-{slug}"):
        assert (await register(api, subject, "dashboard")).status_code == 204


# --- what is written when an order changes ----------------------------------


async def test_a_cash_order_is_news_for_the_store_at_once(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)

    order = await placed(api, shop, cart((salt, 2)))

    [notice] = await notices(db_session)
    assert (notice.kind.value, notice.store_id, str(notice.order_id)) == (
        "new_order",
        shop.store_id,
        order["id"],
    )
    assert notice.title == "New order #1001 · ₹54"
    assert notice.body == "Store pickup · Pay at store"
    [event] = await queue(db_session)
    assert event.kind == "order.status_changed"
    assert event.payload == {
        "order_id": order["id"],
        "previous": None,
        "status": "placed",
        "actor": "customer",
    }
    assert (event.attempts, event.done_at) == (0, None)


async def test_an_online_order_is_news_only_once_it_is_paid(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 2), payment_method="online"))
    assert await notices(db_session) == []
    assert await queue(db_session) == []

    await deliver(api, razorpay, captured(await opened(api, order["id"])))

    [notice] = await notices(db_session)
    assert (notice.kind.value, notice.body) == ("new_order", "Store pickup · Paid online")
    assert [event.payload["status"] for event in await queue(db_session)] == ["placed"]


async def test_the_store_hears_when_a_customer_cancels_but_not_about_its_own_changes(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    address_order = await delivery_order(api, shop, salt, "asha")
    by_staff = await placed(api, shop, cart((salt, 1)), "bina")

    await api.post(f"/v1/orders/{address_order['id']}/cancel", headers=ME)
    await walk(api, shop, by_staff["id"], "confirmed", "cancelled")

    assert [
        (notice.kind.value, notice.title, notice.body) for notice in await notices(db_session)
    ] == [
        ("new_order", "New order #1001 · ₹54", "Asha Patel · Home delivery · Cash on delivery"),
        ("new_order", "New order #1002 · ₹27", "Store pickup · Pay at store"),
        ("cancelled", "Order #1001 cancelled", "Asha Patel cancelled the order."),
    ]
    # Every change is queued; who is told what is decided at delivery time.
    assert [
        (event.payload["status"], event.payload["actor"]) for event in await queue(db_session)
    ] == [
        ("placed", "customer"),
        ("placed", "customer"),
        ("cancelled", "customer"),
        ("confirmed", "staff"),
        ("cancelled", "staff"),
    ]


async def test_an_unpaid_order_that_is_dropped_is_never_mentioned(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 2), payment_method="online"))

    await api.post(f"/v1/orders/{order['id']}/cancel", headers=ME)

    assert await notices(db_session) == []
    # The customer's own devices would hear nothing either (see delivery below).
    sender = FakeSender()
    await register(api, "asha")
    await delivery.deliver_pending(db_session, sender)
    assert sender.sent == []


async def test_a_refund_that_is_due_is_put_in_front_of_the_store(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    order = await paid_online_order(api, shop, salt, razorpay)

    await move(api, shop, order["id"], "cancelled")

    refund = (await notices(db_session))[-1]
    assert (refund.kind.value, refund.title) == ("refund_needed", "Refund needed for order #1001")
    assert refund.body == "₹54 was paid online for an order that is cancelled."
    assert [event.kind for event in await queue(db_session)][-2:] == [
        "order.refund_needed",
        "order.status_changed",
    ]

    # A cash order has no online payment to give back through the provider.
    cash = await placed(api, shop, cart((salt, 1)), "bina")
    await api.post(f"{shop.admin}/orders/{cash['id']}/payment-received", headers=who(STAFF))
    await move(api, shop, cash["id"], "cancelled")
    assert [notice.kind.value for notice in await notices(db_session)].count("refund_needed") == 1


# --- who is pushed what -----------------------------------------------------


async def test_each_change_reaches_the_people_it_concerns(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    other, _ = await a_shop(db_session, "other-mart")
    await everyone_registers(api, shop)
    await everyone_registers(api, other, "other-mart")
    await register(api, "asha")
    await register(api, "bina")
    sender = FakeSender()

    async def after(action: Any) -> dict[str, list[str]]:
        sender.sent.clear()
        await action
        counts = await delivery.deliver_pending(
            db_session, sender, dashboard_url="https://dash.test"
        )
        assert counts["retry"] == counts["gave_up"] == 0
        return {
            name: sender.titles_for(device(subject))
            for name, subject in {
                "customer": "asha",
                "owner": shop.owner,
                "staff": f"{STAFF}-sat-mart",
                "manager": f"{MANAGER}-sat-mart",
                "rider": f"{RIDER}-sat-mart",
            }.items()
            if sender.titles_for(device(subject))
        }

    order: dict[str, Any] = {}

    async def place() -> None:
        order.update(await delivery_order(api, shop, salt))

    new = ["New order #1001 · ₹54"]
    assert await after(place()) == {"owner": new, "staff": new, "manager": new}
    assert await after(move(api, shop, order["id"], "confirmed")) == {
        "customer": ["Order #1001 confirmed"]
    }
    assert await after(move(api, shop, order["id"], "packed")) == {
        "customer": ["Order #1001 is packed"],
        "rider": ["Order #1001 ready for delivery"],
    }
    assert await after(move(api, shop, order["id"], "out_for_delivery")) == {
        "customer": ["Order #1001 is out for delivery"]
    }
    assert await after(move(api, shop, order["id"], "completed")) == {
        "customer": ["Order #1001 delivered"]
    }
    # Nobody else was ever told: not another customer, not another store's people.
    for stranger in ("bina", other.owner, f"{STAFF}-other-mart", f"{RIDER}-other-mart"):
        assert sender.titles_for(device(stranger)) == []


async def test_pushes_carry_what_the_apps_need_to_open_the_order(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await register(api, shop.owner, "dashboard")
    await register(api, "asha")
    order = await delivery_order(api, shop, salt)
    await move(api, shop, order["id"], "confirmed")
    sender = FakeSender()

    counts = await delivery.deliver_pending(db_session, sender, dashboard_url="https://dash.test")

    assert counts == {"events": 2, "sent": 2, "removed_devices": 0, "retry": 0, "gave_up": 0}
    (staff_devices, staff_message, staff_link), (devices, message, link) = sender.sent
    assert staff_devices == [device(shop.owner)]
    assert staff_message.body == "Asha Patel · Home delivery · Cash on delivery"
    assert staff_message.data == {
        "order_id": order["id"],
        "store_id": str(shop.store_id),
        "status": "placed",
    }
    # Clicking a dashboard notification opens the dashboard; the app opens itself.
    assert (staff_link, link) == ("https://dash.test", None)
    assert devices == [device("asha")]
    assert (message.body, message.data["status"]) == ("We're preparing your order.", "confirmed")
    # Delivered once: running again sends nothing.
    sender.sent.clear()
    assert (await delivery.deliver_pending(db_session, sender))["events"] == 0
    assert sender.sent == []


async def test_a_customer_is_not_told_about_their_own_cancellation_but_is_about_the_stores(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    await register(api, shop.owner, "dashboard")
    await register(api, "asha")
    sender = FakeSender()
    own = await placed(api, shop, cart((salt, 1)))
    await api.post(f"/v1/orders/{own['id']}/cancel", headers=ME)
    await delivery.deliver_pending(db_session, sender)

    assert sender.titles_for(device("asha")) == []
    assert sender.titles_for(device(shop.owner)) == [
        "New order #1001 · ₹27",
        "Order #1001 cancelled",
    ]

    sender.sent.clear()
    paid = await paid_online_order(api, shop, salt, razorpay)
    await move(api, shop, paid["id"], "cancelled")
    await delivery.deliver_pending(db_session, sender)

    [(_, to_customer, _)] = [sent for sent in sender.sent if device("asha") in sent[0]]
    assert to_customer.title == "Order #1002 was cancelled"
    assert to_customer.body.startswith("Your payment will be refunded.")
    assert sender.titles_for(device(shop.owner)) == [
        "New order #1002 · ₹54",
        "Refund needed for order #1002",
    ]


async def test_a_pickup_order_is_not_offered_to_delivery_staff(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await register(api, f"{RIDER}-sat-mart", "dashboard")
    await register(api, "asha")
    order = await placed(api, shop, cart((salt, 1)))
    await walk(api, shop, order["id"], "confirmed", "packed", "ready_for_pickup", "completed")
    sender = FakeSender()

    await delivery.deliver_pending(db_session, sender)

    assert sender.titles_for(device(f"{RIDER}-sat-mart")) == []
    assert sender.titles_for(device("asha")) == [
        "Order #1001 confirmed",
        "Order #1001 is packed",
        "Order #1001 is ready for pickup",
        "Order #1001 picked up",
    ]


async def test_two_outlets_of_one_business_do_not_hear_each_others_orders(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    outlet = await add_store(db_session, shop, "sat-mart-two")
    rice = await add_item(db_session, outlet, "Rice")
    await add_member(db_session, outlet, "omar", Role.STAFF)
    await add_member(db_session, outlet, "ravi-two", Role.DELIVERY)
    await everyone_registers(api, shop)
    for subject in ("omar", "ravi-two"):
        await register(api, subject, "dashboard")
    sender = FakeSender()
    address = await an_address(api)
    here = await placed(api, shop, cart((salt, 1), fulfillment="delivery", address_id=address))
    await walk(api, shop, here["id"], "confirmed", "packed")
    await delivery.deliver_pending(db_session, sender)

    assert sender.titles_for(device("omar")) == []
    assert sender.titles_for(device("ravi-two")) == []
    assert sender.titles_for(device("sita-sat-mart")) == ["New order #1001 · ₹27"]
    assert sender.titles_for(device("ravi-sat-mart")) == ["Order #1001 ready for delivery"]

    sender.sent.clear()
    await placed(api, outlet, cart((rice, 1)), "bina")
    await delivery.deliver_pending(db_session, sender)

    assert sender.titles_for(device("omar")) == ["New order #1001 · ₹10"]
    assert sender.titles_for(device("sita-sat-mart")) == []
    # The owner works at both.
    assert sender.titles_for(device(shop.owner)) == ["New order #1001 · ₹10"]


async def test_a_push_goes_to_the_app_it_is_meant_for(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    other, _ = await a_shop(db_session, "other-mart")
    # One person, two apps on two devices: staff here, and a shopper too.
    shopper = other.owner

    async def put(subject: str, app: str) -> str:
        token = f"{app}-app-of-{subject}-{'x' * 20}"
        answer = await api.put(
            "/v1/me/devices", json={"token": token, "app": app}, headers=as_user(subject)
        )
        assert answer.status_code == 204
        return token

    staff_dashboard = await put(shop.owner, "dashboard")
    staff_phone = await put(shop.owner, "customer")
    shopper_dashboard = await put(shopper, "dashboard")
    shopper_phone = await put(shopper, "customer")
    sender = FakeSender()

    order = await placed(api, shop, cart((salt, 1)), shopper)
    await move(api, shop, order["id"], "confirmed")
    await delivery.deliver_pending(db_session, sender)

    assert sender.titles_for(staff_dashboard) == ["New order #1001 · ₹27"]
    assert sender.titles_for(staff_phone) == []
    assert sender.titles_for(shopper_phone) == ["Order #1001 confirmed"]
    assert sender.titles_for(shopper_dashboard) == []


# --- delivery that fails ----------------------------------------------------


async def test_a_device_that_is_gone_is_forgotten_and_one_that_hiccups_is_kept(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await everyone_registers(api, shop)
    await placed(api, shop, cart((salt, 1)))
    sender = FakeSender()
    sender.dead = {device(shop.owner)}
    sender.failing = {device(f"{STAFF}-sat-mart")}

    counts = await delivery.deliver_pending(db_session, sender)

    assert counts == {"events": 1, "sent": 1, "removed_devices": 1, "retry": 0, "gave_up": 0}
    left = set(await db_session.scalars(select(DeviceToken.token)))
    assert left == {device(f"{name}-sat-mart") for name in (STAFF, MANAGER, RIDER)}
    [event] = await queue(db_session)
    assert event.done_at is not None


async def test_when_the_push_service_is_down_delivery_is_retried_then_given_up(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await register(api, shop.owner, "dashboard")
    await placed(api, shop, cart((salt, 1)))
    sender = FakeSender()
    sender.down = True
    now = datetime.now(UTC) + timedelta(seconds=5)

    first = await delivery.deliver_pending(db_session, sender, now=now)

    assert (first["retry"], first["gave_up"], first["sent"]) == (1, 0, 0)
    [event] = await queue(db_session)
    assert (event.attempts, event.done_at, event.last_error) == (
        1,
        None,
        "push service not reachable",
    )
    assert event.next_attempt_at == now + timedelta(minutes=1)
    # Not due yet: left alone.
    assert (await delivery.deliver_pending(db_session, sender, now=now + timedelta(seconds=30)))[
        "events"
    ] == 0

    waits: list[timedelta] = []
    counts = first
    for _ in range(delivery.MAX_ATTEMPTS - 1):
        now = event.next_attempt_at
        counts = await delivery.deliver_pending(db_session, sender, now=now)
        [event] = await queue(db_session)
        waits.append(event.next_attempt_at - now)
    assert waits[:4] == [timedelta(minutes=minutes) for minutes in (2, 4, 8, 16)]
    assert counts["gave_up"] == 1
    assert (event.attempts, event.done_at) == (delivery.MAX_ATTEMPTS, now)

    # Back up again: an abandoned announcement stays abandoned, a waiting one goes out.
    sender.down = False
    await placed(api, shop, cart((salt, 1)), "bina")
    await delivery.deliver_pending(db_session, sender, now=now + timedelta(hours=1))
    assert sender.titles_for(device(shop.owner)) == ["New order #1002 · ₹27"]


async def test_a_retry_succeeds_once_the_service_is_back(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await register(api, shop.owner, "dashboard")
    await placed(api, shop, cart((salt, 1)))
    sender = FakeSender()
    sender.down = True
    now = datetime.now(UTC) + timedelta(seconds=5)
    await delivery.deliver_pending(db_session, sender, now=now)

    sender.down = False
    counts = await delivery.deliver_pending(db_session, sender, now=now + timedelta(minutes=2))

    assert (counts["sent"], counts["retry"]) == (1, 0)
    [event] = await queue(db_session)
    assert (event.done_at, event.last_error) == (now + timedelta(minutes=2), None)


async def test_an_event_being_sent_is_claimed_and_its_row_unlocked(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    """While the push service is called, the event is committed as claimed: no row
    lock or transaction is held, and another sender does not pick it up too."""
    shop, salt = await a_shop(db_session)
    await register(api, shop.owner, "dashboard")
    await placed(api, shop, cart((salt, 1)))
    now = datetime.now(UTC) + timedelta(seconds=5)
    seen_during_send: list[dict[str, int]] = []

    class CheckingSender(FakeSender):
        async def send(
            self, tokens: list[str], message: Message, *, link: str | None = None
        ) -> list[SendResult]:
            # Not inside the claiming transaction any more: a second run sees
            # the claim and has nothing to do.
            assert not db_session.in_nested_transaction()
            seen_during_send.append(await delivery.deliver_pending(db_session, self, now=now))
            return await super().send(tokens, message, link=link)

    counts = await delivery.deliver_pending(db_session, CheckingSender(), now=now)

    assert counts["sent"] == 1
    assert [seen["events"] for seen in seen_during_send] == [0]
    [event] = await queue(db_session)
    assert event.done_at == now


async def test_an_event_whose_sender_stopped_is_sent_again_later(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await register(api, shop.owner, "dashboard")
    await placed(api, shop, cart((salt, 1)))
    now = datetime.now(UTC) + timedelta(seconds=5)

    class StoppingSender(FakeSender):
        async def send(
            self, tokens: list[str], message: Message, *, link: str | None = None
        ) -> list[SendResult]:
            raise asyncio.CancelledError  # the instance was stopped mid-send

    with pytest.raises(asyncio.CancelledError):
        await delivery.deliver_pending(db_session, StoppingSender(), now=now)

    [event] = await queue(db_session)
    assert (event.done_at, event.attempts) == (None, 0)
    assert event.next_attempt_at == now + delivery.CLAIM_FOR
    sender = FakeSender()
    assert (await delivery.deliver_pending(db_session, sender, now=now + timedelta(minutes=1)))[
        "events"
    ] == 0
    later = await delivery.deliver_pending(db_session, sender, now=now + delivery.CLAIM_FOR)
    assert later["sent"] == 1


async def test_without_push_set_up_the_queue_is_cleared_and_old_entries_are_deleted(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await placed(api, shop, cart((salt, 1)))
    await placed(api, shop, cart((salt, 1)), "bina")

    counts = await delivery.deliver_pending(db_session, None, limit=1)
    assert counts["events"] == 1
    await delivery.deliver_pending(db_session, None)

    events = await queue(db_session)
    assert all(event.done_at is not None for event in events)
    assert {event.last_error for event in events} == {"push is not set up"}
    # The dashboard's own list is not affected.
    assert len(await notices(db_session)) == 2

    events[0].done_at = datetime.now(UTC) - timedelta(days=8)
    await db_session.flush()
    assert await delivery.delete_delivered(db_session, older_than=timedelta(days=7)) == 1
    assert [event.id for event in await queue(db_session)] == [events[1].id]


async def test_the_delivery_job_needs_the_tasks_token(
    app: FastAPI, api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    await register(api, shop.owner, "dashboard")
    await placed(api, shop, cart((salt, 1)))
    sender = FakeSender()
    app.dependency_overrides[get_push_sender] = lambda: sender
    url = "/internal/tasks/deliver-notifications"

    assert (await api.post(url)).status_code == 404
    base = get_settings().model_dump()
    app.dependency_overrides[get_settings] = lambda: Settings.model_validate(
        base | {"tasks_token": "scheduler-token", "dashboard_url": "https://dash.test"}
    )
    assert (await api.post(url, headers={"Authorization": "Bearer wrong"})).status_code == 404
    assert sender.sent == []

    done = await api.post(url, headers={"Authorization": "Bearer scheduler-token"})

    assert (done.status_code, done.json()["sent"]) == (200, 1)
    assert sender.sent[0][2] == "https://dash.test"
    cleanup = await api.post("/internal/tasks/cleanup", headers={"Authorization": "Bearer wrong"})
    assert cleanup.status_code == 404
    cleanup = await api.post(
        "/internal/tasks/cleanup", headers={"Authorization": "Bearer scheduler-token"}
    )
    assert cleanup.json() == {"app_errors": 0, "notifications": 0}


async def test_pushes_go_out_right_after_the_request_when_push_is_set_up(
    api: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop, salt = await a_shop(db_session)
    calls: list[object] = []
    sender = FakeSender()

    async def deliver_now(given: object) -> None:
        calls.append(given)

    monkeypatch.setattr(kick, "deliver_now", deliver_now)

    # Not set up: nothing is started.
    await placed(api, shop, cart((salt, 1)))
    await asyncio.sleep(0)
    assert calls == []

    monkeypatch.setattr(kick, "get_push_sender", lambda: sender)
    order = await placed(api, shop, cart((salt, 1)), "bina")
    await asyncio.sleep(0)
    assert calls == [sender]
    # A request that fails announces nothing.
    refused = await move(api, shop, order["id"], "completed")
    await asyncio.sleep(0)
    assert refused.status_code == 409
    assert calls == [sender]
    await move(api, shop, order["id"], "confirmed")
    await asyncio.sleep(0)
    assert calls == [sender, sender]


# --- devices ----------------------------------------------------------------


async def test_a_device_belongs_to_whoever_is_signed_in_on_it(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    token = device("shared-phone")

    async def put(subject: str, **extra: Any) -> int:
        body = {"token": token, "app": "customer"} | extra
        return (await api.put("/v1/me/devices", json=body, headers=as_user(subject))).status_code

    assert await put("asha", platform="android") == 204
    assert await put("asha", platform="android") == 204
    [row] = list(await db_session.scalars(select(DeviceToken)))
    asha = row.user_id
    assert (row.app.value, row.platform) == ("customer", "android")

    # Someone else signs in on the same phone: the device is theirs now.
    assert await put("bina", platform="ios") == 204
    await db_session.refresh(row)
    assert row.user_id != asha
    assert row.platform == "ios"
    assert len(list(await db_session.scalars(select(DeviceToken)))) == 1


async def test_only_staff_get_dashboard_notifications(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    assert (await register(api, "asha", "dashboard")).status_code == 403
    assert (await register(api, shop.owner, "dashboard")).status_code == 204
    assert (
        await api.put("/v1/me/devices", json={"token": device("x"), "app": "customer"})
    ).status_code == 401
    for bad in ({"token": "short", "app": "customer"}, {"token": device("x"), "app": "tv"}):
        assert (await api.put("/v1/me/devices", json=bad, headers=ME)).status_code == 422
    assert list(await db_session.scalars(select(DeviceToken.token))) == [device(shop.owner)]


async def test_signing_out_stops_notifications_for_that_device_only(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await register(api, "asha")
    await register(api, "bina")
    url = "/v1/me/devices/unregister"

    # Nobody can unregister someone else's device.
    assert (await api.post(url, json={"token": device("bina")}, headers=ME)).status_code == 204
    assert len(list(await db_session.scalars(select(DeviceToken)))) == 2
    assert (await api.post(url, json={"token": device("asha")}, headers=ME)).status_code == 204
    assert (await api.post(url, json={"token": device("asha")}, headers=ME)).status_code == 204
    assert (await api.post(url, json={"token": device("asha")})).status_code == 401

    assert list(await db_session.scalars(select(DeviceToken.token))) == [device("bina")]


async def test_only_a_persons_most_recent_devices_are_kept(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await register(api, "asha")
    [first] = list(await db_session.scalars(select(DeviceToken)))
    for n in range(20):
        db_session.add(
            DeviceToken(
                token=f"older-device-{n:02d}-{'x' * 20}",
                user_id=first.user_id,
                app=first.app,
                updated_at=datetime.now(UTC) - timedelta(days=n + 1),
            )
        )
    await db_session.flush()

    await register(api, "asha")

    tokens = set(await db_session.scalars(select(DeviceToken.token)))
    assert len(tokens) == 20
    assert device("asha") in tokens
    assert f"older-device-19-{'x' * 20}" not in tokens


# --- the dashboard's list ---------------------------------------------------


async def test_staff_read_the_stores_notifications_and_mark_them_read(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    other, sugar = await a_shop(db_session, "other-mart")
    for customer in ("asha", "bina", "chitra"):
        await placed(api, shop, cart((salt, 1)), customer)
    await placed(api, other, cart((sugar, 1)), "devi")
    url = f"{shop.admin}/notifications"

    page = (await api.get(f"{url}?limit=2", headers=who(STAFF))).json()

    assert [row["title"] for row in page["items"]] == [
        "New order #1003 · ₹27",
        "New order #1002 · ₹27",
    ]
    assert page["unread"] == 3
    assert set(page["items"][0]) == {
        "id",
        "kind",
        "order_id",
        "title",
        "body",
        "created_at",
        "read_at",
    }
    rest = (await api.get(f"{url}?cursor={page['next_cursor']}", headers=who(STAFF))).json()
    assert [row["title"] for row in rest["items"]] == ["New order #1001 · ₹27"]
    assert rest["next_cursor"] is None

    # Another store's staff can neither read nor mark these.
    theirs = (
        await api.get(f"{other.admin}/notifications", headers=who(STAFF, "other-mart"))
    ).json()
    assert [row["title"] for row in theirs["items"]] == ["New order #1001 · ₹27"]
    stranger = await api.post(
        f"{other.admin}/notifications/read",
        json={"ids": [page["items"][0]["id"]]},
        headers=who(STAFF, "other-mart"),
    )
    assert stranger.status_code == 204
    assert (await api.get(url, headers=who(STAFF))).json()["unread"] == 3
    assert (await api.get(url, headers=who(STAFF, "other-mart"))).status_code == 404

    one = await api.post(f"{url}/read", json={"ids": [page["items"][0]["id"]]}, headers=who(STAFF))
    assert one.status_code == 204
    after = (await api.get(url, headers=who(MANAGER))).json()
    # Read for one is read for all: it is the store's list.
    assert after["unread"] == 2
    assert [row["read_at"] is not None for row in after["items"]] == [True, False, False]

    assert (await api.post(f"{url}/read", json={}, headers=who(STAFF))).status_code == 204
    assert (await api.get(url, headers=who(STAFF))).json()["unread"] == 0
    assert (await api.get(f"{other.admin}/notifications", headers=as_user(other.owner))).json()[
        "unread"
    ] == 1
    # Delivery staff have their own screen; this list is not for them.
    assert (await api.get(url, headers=who(RIDER))).status_code == 403
    assert (await api.post(f"{url}/read", json={}, headers=who(RIDER))).status_code == 403
    assert (await api.get(url)).status_code == 401


# --- the words --------------------------------------------------------------


@pytest.mark.parametrize(
    ("paise", "text"),
    [
        (0, "₹0"),
        (5400, "₹54"),
        (5450, "₹54.5"),
        (5405, "₹54.05"),
        (99900, "₹999"),
        (100000, "₹1,000"),
        (12345600, "₹1,23,456"),
        (1234567890, "₹1,23,45,678.9"),
        (-250, "-₹2.5"),
    ],
)
def test_amounts_are_written_the_indian_way(paise: int, text: str) -> None:
    assert messages.rupees(paise) == text


def an_order(**values: Any) -> Order:
    return Order(
        **(
            {
                "order_no": 1001,
                "total_paise": 5400,
                "fulfillment": Fulfillment.DELIVERY,
                "payment_method": PaymentMethod.COD,
                "payment_status": PaymentStatus.PENDING,
                "status": S.PLACED,
                "customer_name": "Asha",
            }
            | values
        )
    )


def test_delivery_staff_are_told_whether_to_collect_cash() -> None:
    cash = messages.for_delivery(an_order(), S.CONFIRMED, S.PACKED)
    paid = messages.for_delivery(an_order(payment_status=PaymentStatus.PAID), S.CONFIRMED, S.PACKED)
    online = messages.for_delivery(
        an_order(payment_method=PaymentMethod.ONLINE, payment_status=PaymentStatus.PAID),
        S.CONFIRMED,
        S.PACKED,
    )

    assert cash is not None and cash.body == "Asha · Collect ₹54 cash"
    assert paid is not None and paid.body == "Asha · Already paid"
    assert online is not None and online.body == "Asha · Already paid"
    assert messages.for_delivery(an_order(), S.PACKED, S.OUT_FOR_DELIVERY) is None
    assert (
        messages.for_delivery(an_order(fulfillment=Fulfillment.PICKUP), S.CONFIRMED, S.PACKED)
        is None
    )


def test_customers_are_not_told_about_steps_that_are_not_news() -> None:
    order = an_order()

    assert messages.for_customer(order, S.PLACED, "SAT MART") is None
    assert messages.for_customer(order, S.PENDING_PAYMENT, "SAT MART") is None
    ready = messages.for_customer(
        an_order(fulfillment=Fulfillment.PICKUP), S.READY_FOR_PICKUP, "SAT MART"
    )
    assert ready is not None and ready.body == "Please collect it from SAT MART."
    unpaid = messages.for_customer(order, S.CANCELLED, "SAT MART")
    assert unpaid is not None and unpaid.body == "Contact the store if you have any questions."


# --- talking to Firebase ----------------------------------------------------

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_KEY = _KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
FID = "c" * 22
LONG_TOKEN = "d" * 150


class FakeFirebase:
    def __init__(self) -> None:
        self.sign_ins: list[dict[str, Any]] = []
        self.pushes: list[tuple[str, str, dict[str, Any]]] = []
        self.answers: dict[str, httpx.Response] = {}
        self.sign_in_status = 200
        self.unreachable = False
        self.sender = FcmSender(
            project_id="sat-mart-test",
            client_email="push@sat-mart-test.iam.gserviceaccount.com",
            private_key=PRIVATE_KEY,
            transport=httpx.MockTransport(self._handle),
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError("no route")
        if request.url.host == "oauth2.googleapis.com":
            form = dict(pair.split("=", 1) for pair in request.content.decode().split("&"))
            self.sign_ins.append(
                jwt.decode(
                    form["assertion"],
                    _KEY.public_key(),
                    algorithms=["RS256"],
                    audience="https://oauth2.googleapis.com/token",
                )
            )
            if self.sign_in_status != 200:
                return httpx.Response(self.sign_in_status, json={"error": "invalid_grant"})
            return httpx.Response(
                200, json={"access_token": f"access-{len(self.sign_ins)}", "expires_in": 3600}
            )
        body = json.loads(request.content)["message"]
        device_id = body.get("token") or body.get("fid")
        self.pushes.append((str(request.url), request.headers["authorization"], body))
        return self.answers.get(device_id, httpx.Response(200, json={"name": "sent"}))


def fcm_error(status: int, code: str, message: str = "") -> httpx.Response:
    return httpx.Response(
        status,
        json={"error": {"status": code, "message": message, "details": [{"errorCode": code}]}},
    )


HELLO = Message("New order #1001", "Asha · Home delivery", {"order_id": "o1"})


def test_old_and_new_kinds_of_device_id_are_told_apart() -> None:
    assert target(FID) == {"fid": FID}
    assert target(LONG_TOKEN) == {"token": LONG_TOKEN}
    assert target("abc:APA91b-short") == {"token": "abc:APA91b-short"}


async def test_a_push_is_sent_with_a_signed_in_request() -> None:
    firebase = FakeFirebase()

    results = await firebase.sender.send([FID, LONG_TOKEN], HELLO, link="https://dash.test")
    await firebase.sender.send([FID], HELLO)

    assert [(result.token, result.ok, result.dead) for result in results] == [
        (FID, True, False),
        (LONG_TOKEN, True, False),
    ]
    # Signed in once; the access token is reused.
    [claims] = firebase.sign_ins
    assert claims["iss"] == "push@sat-mart-test.iam.gserviceaccount.com"
    assert claims["scope"] == "https://www.googleapis.com/auth/firebase.messaging"
    assert claims["exp"] - claims["iat"] == 3600
    url, authorization, body = firebase.pushes[0]
    assert url == "https://fcm.googleapis.com/v1/projects/sat-mart-test/messages:send"
    assert authorization == "Bearer access-1"
    assert body == {
        "fid": FID,
        "notification": {"title": "New order #1001", "body": "Asha · Home delivery"},
        "data": {"order_id": "o1"},
        "android": {
            "priority": "HIGH",
            "notification": {"channel_id": "orders", "sound": "default"},
        },
        "apns": {"payload": {"aps": {"sound": "default"}}},
        "webpush": {"fcm_options": {"link": "https://dash.test"}},
    }
    assert firebase.pushes[1][2]["token"] == LONG_TOKEN
    assert "webpush" not in firebase.pushes[2][2]
    assert await firebase.sender.send([], HELLO) == []


async def test_firebase_says_which_devices_are_gone() -> None:
    firebase = FakeFirebase()
    firebase.answers = {
        "gone-404": fcm_error(404, "UNREGISTERED"),
        "gone-code": fcm_error(410, "UNREGISTERED"),
        "bad-token": fcm_error(
            400, "INVALID_ARGUMENT", "The registration token is not a valid FCM registration token"
        ),
        "bad-request": fcm_error(400, "INVALID_ARGUMENT", "Invalid JSON payload"),
        "busy": fcm_error(503, "UNAVAILABLE"),
        "quota": fcm_error(429, "QUOTA_EXCEEDED"),
        "garbage": httpx.Response(500, text="<html>oops</html>"),
    }
    names = [
        "gone-404",
        "gone-code",
        "bad-token",
        "bad-request",
        "busy",
        "quota",
        "garbage",
        "fine",
    ]

    results = await firebase.sender.send(names, HELLO)

    assert {result.token: (result.ok, result.dead) for result in results} == {
        "gone-404": (False, True),
        "gone-code": (False, True),
        "bad-token": (False, True),
        "bad-request": (False, False),
        "busy": (False, False),
        "quota": (False, False),
        "garbage": (False, False),
        "fine": (True, False),
    }
    assert results[4].error == "503 UNAVAILABLE"


async def test_trouble_reaching_firebase_is_reported_as_one_failure() -> None:
    refused = FakeFirebase()
    refused.sign_in_status = 401
    with pytest.raises(PushError, match="401"):
        await refused.sender.send([FID], HELLO)
    assert refused.pushes == []

    unreachable = FakeFirebase()
    unreachable.unreachable = True
    with pytest.raises(PushError, match="not reachable"):
        await unreachable.sender.send([FID], HELLO)

    broken_key = FcmSender(
        project_id="p",
        client_email="e",
        private_key="not a key",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
    )
    with pytest.raises(PushError, match="sign-in failed"):
        await broken_key.send([FID], HELLO)


def test_push_is_off_until_a_service_account_is_given() -> None:
    base = get_settings().model_dump()

    def settings(value: str | None) -> Settings:
        return Settings.model_validate(base | {"fcm_service_account": value})

    assert build_sender(settings(None)) is None
    account = {"project_id": "p", "client_email": "e@p", "private_key": PRIVATE_KEY}
    assert isinstance(build_sender(settings(json.dumps(account))), FcmSender)
    for broken in ("not json", json.dumps({"project_id": "p"}), json.dumps(["a list"])):
        with pytest.raises(RuntimeError, match="FCM_SERVICE_ACCOUNT"):
            build_sender(settings(broken))
