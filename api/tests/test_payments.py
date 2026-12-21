"""Online payment: opening it, confirming it from the app and from the webhook."""

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.catalogue.models import Item
from app.modules.notifications.models import StaffNotice, StaffNoticeKind
from app.modules.orders import service as order_service
from app.modules.orders.models import Actor, Order, OrderStatus, PaymentStatus
from app.modules.payments.gateway import (
    GatewayError,
    RazorpayGateway,
    build_gateway,
    get_payment_gateway,
)
from app.modules.payments.models import (
    Payment,
    PaymentRecordStatus,
    Refund,
    RefundReason,
)
from app.modules.payments.service import to_e164_india
from tests.conftest import FakeRazorpay, FakeTokenVerifier, as_user
from tests.helpers import Shop, add_item, make_shop
from tests.test_orders import ME, cart, order_row, placed, reserved

S = OrderStatus


class Checkout:
    """A shop with one item and one online order waiting for payment."""

    shop: Shop
    item: Item
    order: dict[str, Any]

    @classmethod
    async def make(cls, api: AsyncClient, session: AsyncSession, qty: int = 2) -> "Checkout":
        self = cls()
        self.shop = await make_shop(session, "sat-mart")
        self.item = await add_item(session, self.shop, "Tata Salt", price_paise=2700, stock=5)
        self.order = await placed(api, self.shop, cart((self.item, qty), payment_method="online"))
        return self

    @property
    def id(self) -> str:
        return self.order["id"]


async def start(api: AsyncClient, order_id: str, headers: dict[str, str] = ME) -> Any:
    return await api.post(f"/v1/orders/{order_id}/payment", headers=headers)


async def opened(api: AsyncClient, order_id: str) -> str:
    response = await start(api, order_id)
    assert response.status_code == 200, response.text
    return response.json()["provider_order_id"]


def captured(
    provider_order_id: str, amount: int = 5400, payment_id: str = "pay_1"
) -> dict[str, Any]:
    return {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {"id": payment_id, "order_id": provider_order_id, "amount": amount}
            }
        },
    }


def failed(provider_order_id: str, payment_id: str = "pay_bad") -> dict[str, Any]:
    return captured(provider_order_id, payment_id=payment_id) | {"event": "payment.failed"}


async def deliver(api: AsyncClient, razorpay: FakeRazorpay, event: dict[str, Any]) -> Any:
    body, headers = razorpay.webhook(event)
    return await api.post("/v1/webhooks/razorpay", content=body, headers=headers)


async def payments(session: AsyncSession) -> list[Payment]:
    rows = list(await session.scalars(select(Payment).order_by(Payment.id)))
    for row in rows:
        await session.refresh(row)
    return rows


# --- opening a payment ------------------------------------------------------


async def test_the_app_gets_what_it_needs_to_open_the_checkout(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay, verifier: FakeTokenVerifier
) -> None:
    checkout = await Checkout.make(api, db_session)
    # Phone and email come from the login token.
    verifier.phones["asha"] = "919876543210"
    verifier.emails["asha"] = "a@b.in"

    response = await start(api, checkout.id)

    assert response.status_code == 200
    assert response.json() == {
        "provider": "razorpay",
        "key_id": "rzp_test_key",
        "provider_order_id": "order_fake1",
        "amount_paise": 5400,
        "currency": "INR",
        "prefill_contact": "+919876543210",
        "prefill_email": "a@b.in",
    }
    # The amount is the server's total, and the secret never leaves the API.
    assert razorpay.requests == [
        {
            "amount": 5400,
            "currency": "INR",
            "receipt": "order-1001",
            "notes": {"order_id": checkout.id},
        }
    ]
    assert FakeRazorpay.KEY_SECRET not in response.text
    (payment,) = await payments(db_session)
    assert (payment.status, payment.amount_paise) == (PaymentRecordStatus.CREATED, 5400)


async def test_asking_again_returns_the_same_payment(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)

    first = await opened(api, checkout.id)
    second = await opened(api, checkout.id)

    assert first == second
    assert len(razorpay.requests) == 1
    assert len(await payments(db_session)) == 1


async def test_a_payment_cannot_be_opened_for_an_order_that_does_not_need_one(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    cash = await placed(api, checkout.shop, cart((checkout.item, 1)))
    late = await placed(api, checkout.shop, cart((checkout.item, 1), payment_method="online"))
    await db_session.execute(
        update(Order)
        .where(Order.id == UUID(late["id"]))
        .values(payment_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await api.post(f"/v1/orders/{checkout.id}/cancel", headers=ME)

    async def code(order_id: str, headers: dict[str, str] = ME) -> tuple[int, str]:
        response = await start(api, order_id, headers)
        return response.status_code, response.json()["code"]

    assert await code(cash["id"]) == (409, "payment.not_online")
    assert await code(late["id"]) == (409, "payment.window_closed")
    assert await code(checkout.id) == (409, "payment.order_closed")
    assert await code(late["id"], as_user("someone-else")) == (404, "order.not_found")
    assert (await start(api, late["id"], {})).status_code == 401
    assert razorpay.requests == []


async def test_the_customer_can_try_again_when_the_provider_is_down(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    razorpay.down = True

    response = await start(api, checkout.id)

    assert response.status_code == 502
    assert response.json()["code"] == "payment.provider_unavailable"
    assert await payments(db_session) == []
    # The order is still there, waiting, with its stock held.
    assert (await order_row(db_session, checkout.id)).status is S.PENDING_PAYMENT
    assert await reserved(db_session, checkout.item) == 2

    razorpay.down = False
    assert (await start(api, checkout.id)).status_code == 200


async def test_payment_endpoints_say_so_when_payments_are_not_set_up(
    app: FastAPI, api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    app.dependency_overrides[get_payment_gateway] = lambda: None

    response = await start(api, checkout.id)
    body, headers = razorpay.webhook(captured("order_fake1"))
    webhook = await api.post("/v1/webhooks/razorpay", content=body, headers=headers)

    assert (response.status_code, response.json()["code"]) == (503, "payment.not_configured")
    assert webhook.status_code == 401


# --- confirming from the app ------------------------------------------------


async def test_a_signed_result_from_the_checkout_marks_the_order_paid(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)
    result = {
        "razorpay_order_id": provider_order,
        "razorpay_payment_id": "pay_1",
        "razorpay_signature": razorpay.payment_signature(provider_order, "pay_1"),
    }

    response = await api.post(f"/v1/orders/{checkout.id}/payment/verify", json=result, headers=ME)
    again = await api.post(f"/v1/orders/{checkout.id}/payment/verify", json=result, headers=ME)

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["payment_status"]) == ("placed", "paid")
    assert again.json() == response.json()
    (payment,) = await payments(db_session)
    assert (payment.status, payment.provider_payment_id) == (PaymentRecordStatus.PAID, "pay_1")
    # A paid order still holds its stock until the shop completes it.
    assert await reserved(db_session, checkout.item) == 2
    assert (await start(api, checkout.id)).json()["code"] == "payment.already_paid"


@pytest.mark.parametrize("signature", ["", "0" * 64, "not-hex", "ünïcode", "{right}0", "{other}"])
async def test_a_result_with_a_wrong_signature_changes_nothing(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay, signature: str
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)
    signature = signature.replace(
        "{right}", razorpay.payment_signature(provider_order, "pay_1")
    ).replace("{other}", razorpay.payment_signature(provider_order, "pay_2"))

    response = await api.post(
        f"/v1/orders/{checkout.id}/payment/verify",
        json={
            "razorpay_order_id": provider_order,
            "razorpay_payment_id": "pay_1",
            "razorpay_signature": signature,
        },
        headers=ME,
    )

    assert response.status_code == 422
    order = await order_row(db_session, checkout.id)
    assert (order.status, order.payment_status) == (S.PENDING_PAYMENT, PaymentStatus.PENDING)


async def test_a_real_payment_for_one_order_cannot_pay_for_another(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session, qty=1)
    expensive = await placed(api, checkout.shop, cart((checkout.item, 4), payment_method="online"))
    cheap_provider_order = await opened(api, checkout.id)
    await opened(api, expensive["id"])
    # A genuine, correctly signed result, but for the cheap order.
    result = {
        "razorpay_order_id": cheap_provider_order,
        "razorpay_payment_id": "pay_1",
        "razorpay_signature": razorpay.payment_signature(cheap_provider_order, "pay_1"),
    }

    response = await api.post(
        f"/v1/orders/{expensive['id']}/payment/verify", json=result, headers=ME
    )
    stranger = await api.post(
        f"/v1/orders/{checkout.id}/payment/verify", json=result, headers=as_user("someone-else")
    )

    assert (response.status_code, response.json()["code"]) == (422, "payment.mismatch")
    assert stranger.status_code == 404
    assert (await order_row(db_session, expensive["id"])).payment_status is PaymentStatus.PENDING
    assert (await order_row(db_session, checkout.id)).payment_status is PaymentStatus.PENDING


# --- the webhook ------------------------------------------------------------


async def test_the_webhook_marks_an_order_paid_even_if_the_app_never_reports_back(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)

    first = await deliver(api, razorpay, captured(provider_order))
    # Razorpay repeats events, and sends order.paid for the same payment.
    second = await deliver(api, razorpay, captured(provider_order))
    third = await deliver(api, razorpay, captured(provider_order) | {"event": "order.paid"})

    assert [r.status_code for r in (first, second, third)] == [200, 200, 200]
    assert first.json() == {"status": "applied"}
    order = await order_row(db_session, checkout.id)
    assert (order.status, order.payment_status) == (S.PLACED, PaymentStatus.PAID)
    assert await reserved(db_session, checkout.item) == 2


@pytest.mark.parametrize("tamper", ["signature", "body", "missing", "wrong-secret"])
async def test_a_webhook_call_that_is_not_from_razorpay_is_refused(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay, tamper: str
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)
    body, headers = razorpay.webhook(captured(provider_order))
    if tamper == "signature":
        headers["X-Razorpay-Signature"] = "0" * 64
    elif tamper == "body":
        body = body.replace(b"5400", b"5401")
    elif tamper == "missing":
        del headers["X-Razorpay-Signature"]
    else:
        # Signed with the checkout key instead of the webhook secret.
        headers["X-Razorpay-Signature"] = razorpay.payment_signature(provider_order, "pay_1")

    response = await api.post("/v1/webhooks/razorpay", content=body, headers=headers)

    assert response.status_code == 401
    assert (await order_row(db_session, checkout.id)).payment_status is PaymentStatus.PENDING


async def test_a_payment_of_the_wrong_amount_does_not_pay_for_the_order(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)

    response = await deliver(api, razorpay, captured(provider_order, amount=100))

    assert response.status_code == 200
    order = await order_row(db_session, checkout.id)
    assert (order.status, order.payment_status) == (S.PENDING_PAYMENT, PaymentStatus.PENDING)


async def test_events_that_are_not_ours_are_acknowledged_and_ignored(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)

    events: list[dict[str, Any]] = [
        captured("order_from_another_app"),
        {"event": "refund.created", "payload": {}},
        {"event": "payment.captured"},
        {"event": "payment.captured", "payload": {"payment": "nonsense"}},
        captured(provider_order) | {"event": "payment.authorized"},
    ]
    outcomes = [(await deliver(api, razorpay, event)).json()["status"] for event in events]
    body, headers = razorpay.webhook({})
    not_json = b"not json"
    _, bad_headers = razorpay.webhook({})
    unreadable = await api.post(
        "/v1/webhooks/razorpay",
        content=not_json,
        headers=bad_headers | {"X-Razorpay-Signature": _sign(razorpay, not_json)},
    )

    assert outcomes == ["unknown_payment", "ignored", "ignored", "ignored", "ignored"]
    assert (await api.post("/v1/webhooks/razorpay", content=body, headers=headers)).json() == {
        "status": "ignored"
    }
    assert unreadable.status_code == 400
    assert (await order_row(db_session, checkout.id)).payment_status is PaymentStatus.PENDING


def _sign(razorpay: FakeRazorpay, body: bytes) -> str:
    return hmac.new(razorpay.WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


async def test_after_a_failed_attempt_the_customer_can_pay_again(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    first_attempt = await opened(api, checkout.id)

    await deliver(api, razorpay, failed(first_attempt))

    order = await order_row(db_session, checkout.id)
    assert (order.status, order.payment_status) == (S.PENDING_PAYMENT, PaymentStatus.FAILED)
    assert await reserved(db_session, checkout.item) == 2

    # Trying again uses the same provider order, which can be paid only once.
    second_attempt = await opened(api, checkout.id)
    assert second_attempt == first_attempt
    await deliver(api, razorpay, captured(second_attempt, payment_id="pay_2"))
    # A late "failed" for the paid attempt must not undo the payment.
    await deliver(api, razorpay, failed(second_attempt))

    order = await order_row(db_session, checkout.id)
    assert (order.status, order.payment_status) == (S.PLACED, PaymentStatus.PAID)
    (payment,) = await payments(db_session)
    assert (payment.status, payment.provider_payment_id) == (PaymentRecordStatus.PAID, "pay_2")
    assert await refund_notices(db_session) == []


@pytest.mark.parametrize("ended_by", ["customer", "time"])
async def test_money_that_arrives_for_a_cancelled_order_is_marked_for_refund(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay, ended_by: str
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)
    if ended_by == "customer":
        await api.post(f"/v1/orders/{checkout.id}/cancel", headers=ME)
    else:
        await db_session.execute(
            update(Order).values(payment_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        assert await order_service.expire_unpaid_orders(db_session) == 1
    # Someone else buys the stock that was freed.
    await placed(api, checkout.shop, cart((checkout.item, 5)), who="bina")

    response = await deliver(api, razorpay, captured(provider_order))

    assert response.json() == {"status": "applied"}
    order = await order_row(db_session, checkout.id)
    # The order is not brought back: its stock is gone. Staff see it needs a refund.
    assert (order.status, order.payment_status) == (S.CANCELLED, PaymentStatus.REFUND_PENDING)
    assert order.stock_reserved is False
    assert await reserved(db_session, checkout.item) == 5
    (payment,) = await payments(db_session)
    assert payment.status is PaymentRecordStatus.PAID


async def refund_notices(session: AsyncSession) -> list[str]:
    rows = await session.scalars(
        select(StaffNotice).where(StaffNotice.kind == StaffNoticeKind.REFUND_NEEDED)
    )
    return [row.body or "" for row in rows]


async def refund_rows(session: AsyncSession) -> list[Refund]:
    return list(await session.scalars(select(Refund).order_by(Refund.created_at)))


async def test_money_taken_twice_for_one_order_is_refunded(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    checkout = await Checkout.make(api, db_session)
    provider_order = await opened(api, checkout.id)
    await deliver(api, razorpay, captured(provider_order, payment_id="pay_2"))
    order = await order_row(db_session, checkout.id)
    await order_service.transition(db_session, order, S.CONFIRMED, actor=Actor.STAFF)

    # The bank completes an earlier attempt after all; the provider repeats it.
    for _ in range(2):
        await deliver(api, razorpay, captured(provider_order, payment_id="pay_1"))
    # Repeats of the payment that counted are not extra money.
    await deliver(api, razorpay, captured(provider_order, payment_id="pay_2"))

    order = await order_row(db_session, checkout.id)
    assert (order.status, order.payment_status) == (S.CONFIRMED, PaymentStatus.PAID)
    (payment,) = await payments(db_session)
    assert payment.provider_payment_id == "pay_2"
    # The extra money goes back by itself, once; nobody has to be told.
    (refund,) = await refund_rows(db_session)
    assert (refund.provider_payment_id, refund.reason, refund.amount_paise) == (
        "pay_1",
        RefundReason.PAID_TWICE,
        payment.amount_paise,
    )
    assert await refund_notices(db_session) == []


async def test_a_second_payment_record_paid_for_a_paid_order_is_refunded(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    """Two provider orders for one order (an earlier one marked failed) both
    paid: the order stays as it is and the extra payment is refunded."""
    checkout = await Checkout.make(api, db_session)
    first_attempt = await opened(api, checkout.id)
    await db_session.execute(update(Payment).values(status=PaymentRecordStatus.FAILED))
    second_attempt = await opened(api, checkout.id)
    assert second_attempt != first_attempt
    await deliver(api, razorpay, captured(second_attempt, payment_id="pay_2"))

    await deliver(api, razorpay, captured(first_attempt, payment_id="pay_1"))

    order = await order_row(db_session, checkout.id)
    assert (order.status, order.payment_status) == (S.PLACED, PaymentStatus.PAID)
    assert [p.status for p in await payments(db_session)] == [
        PaymentRecordStatus.PAID,
        PaymentRecordStatus.PAID,
    ]
    (refund,) = await refund_rows(db_session)
    assert (refund.provider_payment_id, refund.reason) == ("pay_1", RefundReason.PAID_TWICE)
    assert await refund_notices(db_session) == []


# --- the Razorpay client ----------------------------------------------------


def gateway(handler: Any) -> RazorpayGateway:
    return RazorpayGateway(
        key_id="rzp_test_key",
        key_secret="s3cret",  # noqa: S106 - not a real secret
        webhook_secret=None,
        transport=httpx.MockTransport(handler),
    )


async def test_the_client_signs_in_with_the_key_pair() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "order_X", "amount": 5400, "currency": "INR"})

    order = await gateway(handler).create_order(
        amount_paise=5400, receipt="r" * 60, notes={"order_id": "o"}
    )

    (request,) = seen
    assert str(request.url) == "https://api.razorpay.com/v1/orders"
    assert (
        request.headers["authorization"]
        == "Basic " + base64.b64encode(b"rzp_test_key:s3cret").decode()
    )
    assert (order.id, order.amount_paise, order.currency) == ("order_X", 5400, "INR")
    # Razorpay allows 40 characters for a receipt.
    assert len(json.loads(request.content)["receipt"]) == 40


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(401, json={"error": {"description": "bad key s3cret"}}),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"unexpected": True}),
        httpx.ConnectTimeout("slow"),
    ],
)
async def test_a_provider_failure_is_reported_without_leaking_the_secret(answer: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    with pytest.raises(GatewayError) as error:
        await gateway(handler).create_order(amount_paise=1, receipt="r", notes={})

    assert "s3cret" not in str(error.value)


def test_without_a_webhook_secret_no_webhook_is_trusted() -> None:
    assert not gateway(None).webhook_signature_is_valid(body=b"{}", signature="")


def test_payments_are_off_unless_both_keys_are_set() -> None:
    base = {"database_url": "postgresql+asyncpg://u:p@localhost/db"}

    assert build_gateway(Settings.model_validate(base)) is None
    assert build_gateway(Settings.model_validate(base | {"razorpay_key_id": "rzp"})) is None
    assert (
        build_gateway(
            Settings.model_validate(base | {"razorpay_key_id": "rzp", "razorpay_key_secret": "s"})
        )
        is not None
    )


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("919876543210", "+919876543210"),
        ("+91 98765 43210", "+919876543210"),
        ("9876543210", "+919876543210"),
        ("09876543210", "+919876543210"),
        ("1234567890", None),
        ("98765", None),
        (None, None),
        ("", None),
    ],
)
def test_phone_numbers_are_given_to_the_checkout_in_the_form_it_accepts(
    phone: str | None, expected: str | None
) -> None:
    assert to_e164_india(phone) == expected
