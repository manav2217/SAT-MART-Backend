"""Online payments given back through Razorpay by itself, and never twice."""

from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications.models import StaffNotice, StaffNoticeKind
from app.modules.orders.models import Order, PaymentStatus
from app.modules.payments import refunds
from app.modules.payments.gateway import GatewayError
from app.modules.payments.models import Refund, RefundReason, RefundStatus
from tests.conftest import FakeRazorpay
from tests.helpers import Shop
from tests.test_orders import cart, order_row, placed
from tests.test_payments import captured, deliver, opened
from tests.test_staff_orders import MANAGER, STAFF, a_shop, move, paid_online_order, who

R = RefundStatus
AMOUNT = 5400  # two salts at ₹27


async def refund_row(session: AsyncSession) -> Refund:
    (row,) = (await session.scalars(select(Refund))).all()
    await session.refresh(row)
    return row


async def all_refunds(session: AsyncSession) -> list[Refund]:
    return list((await session.scalars(select(Refund))).all())


async def make_due(session: AsyncSession) -> None:
    """Skips the wait before the next try or check."""
    await session.execute(update(Refund).values(next_attempt_at=func.now()))


async def send(session: AsyncSession, razorpay: FakeRazorpay) -> dict[str, int]:
    await make_due(session)
    return await refunds.send_due(session, razorpay.gateway)


async def failed_notices(session: AsyncSession) -> list[str]:
    rows = await session.scalars(
        select(StaffNotice).where(StaffNotice.kind == StaffNoticeKind.REFUND_NEEDED)
    )
    return [row.title for row in rows]


async def cancelled_paid_order(
    api: AsyncClient, session: AsyncSession, razorpay: FakeRazorpay
) -> tuple[Shop, dict[str, Any]]:
    shop, salt = await a_shop(session)
    order = await paid_online_order(api, shop, salt, razorpay)
    response = await move(api, shop, order["id"], "cancelled")
    assert response.status_code == 200, response.text
    return shop, order


def refund_event(name: str, refund_id: str, status: str, amount: int = AMOUNT) -> dict[str, Any]:
    return {
        "event": name,
        "payload": {
            "refund": {
                "entity": {
                    "id": refund_id,
                    "payment_id": "pay_1",
                    "amount": amount,
                    "status": status,
                }
            }
        },
    }


# --- the usual way ----------------------------------------------------------


async def test_cancelling_a_paid_online_order_refunds_it_by_itself(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, order = await cancelled_paid_order(api, db_session, razorpay)

    refund = await refund_row(db_session)
    assert (refund.status, refund.reason, refund.amount_paise, refund.provider_payment_id) == (
        R.QUEUED,
        RefundReason.CANCELLED,
        AMOUNT,
        "pay_1",
    )

    counts = await send(db_session, razorpay)

    assert counts["refunds_started"] == 1
    (request,) = razorpay.refund_requests
    assert request["payment_id"] == "pay_1"
    assert request["body"] == {
        "amount": AMOUNT,
        "speed": "normal",
        "notes": {"refund_id": str(refund.id)},
    }
    assert request["idempotency_key"] == str(refund.id)
    refund = await refund_row(db_session)
    assert (refund.status, refund.provider_refund_id) == (R.STARTED, "rfnd_fake1")
    # Not done until Razorpay says so.
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.REFUND_PENDING

    view = (await api.get(f"{shop.admin}/orders/{order['id']}", headers=who(STAFF))).json()
    assert [(r["status"], r["amount_paise"]) for r in view["refunds"]] == [("started", AMOUNT)]
    assert "Refund started in Razorpay" in [event["note"] for event in view["history"]]

    # Razorpay finishes it; the next check sees that.
    razorpay.refunds["rfnd_fake1"]["status"] = "processed"
    counts = await send(db_session, razorpay)

    assert counts["refunds_done"] == 1
    assert (await refund_row(db_session)).status is R.PROCESSED
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.REFUNDED
    # Done means done: nothing more is asked or sent.
    await send(db_session, razorpay)
    assert len(razorpay.refund_requests) == 1
    assert await failed_notices(db_session) == []


async def test_razorpays_event_finishes_a_refund(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    _, order = await cancelled_paid_order(api, db_session, razorpay)
    await send(db_session, razorpay)

    response = await deliver(
        api, razorpay, refund_event("refund.processed", "rfnd_fake1", "processed")
    )

    assert response.json()["status"] == "applied"
    assert (await refund_row(db_session)).status is R.PROCESSED
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.REFUNDED
    # The same event again changes nothing.
    await deliver(api, razorpay, refund_event("refund.processed", "rfnd_fake1", "processed"))
    assert len(razorpay.refund_requests) == 1


async def test_a_refund_that_razorpay_finishes_at_once_is_done_at_once(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    razorpay.new_refund_status = "processed"
    _, order = await cancelled_paid_order(api, db_session, razorpay)

    await send(db_session, razorpay)

    assert (await refund_row(db_session)).status is R.PROCESSED
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.REFUNDED


# --- never twice ------------------------------------------------------------


async def test_queueing_the_same_payment_again_does_nothing(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    _, order = await cancelled_paid_order(api, db_session, razorpay)
    row = await order_row(db_session, order["id"])

    for reason in (RefundReason.CANCELLED, RefundReason.PAID_TWICE):
        await refunds.queue(
            db_session, row, provider_payment_id="pay_1", amount_paise=AMOUNT, reason=reason
        )
    await refunds.queue_for_cancelled_order(db_session, row)
    await send(db_session, razorpay)
    await send(db_session, razorpay)

    assert len(await all_refunds(db_session)) == 1
    assert len(razorpay.refund_requests) == 1


async def test_a_lost_answer_is_not_a_reason_to_refund_again(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    """Razorpay made the refund but the answer never came back (a dropped
    connection, or the server stopping). The next try finds it and takes it over."""
    _shop, _order = await cancelled_paid_order(api, db_session, razorpay)
    razorpay.lose_next_refund_answer = True

    first = await send(db_session, razorpay)
    assert first["refunds_retry"] == 1
    assert (await refund_row(db_session)).status is R.QUEUED

    await send(db_session, razorpay)

    assert len(razorpay.refunds) == 1
    assert len(razorpay.refund_requests) == 1
    refund = await refund_row(db_session)
    assert (refund.status, refund.provider_refund_id) == (R.STARTED, "rfnd_fake1")


async def test_a_sender_that_stopped_midway_is_taken_over_without_a_second_refund(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    """A sender claimed the refund, asked Razorpay, and died before recording."""
    _shop, _order = await cancelled_paid_order(api, db_session, razorpay)
    await razorpay.gateway.refund_payment(
        payment_id="pay_1", amount_paise=AMOUNT, idempotency_key="k", notes={}
    )
    await db_session.execute(update(Refund).values(status=R.SENDING, attempts=1))

    # While its claim lasts, nobody else touches it.
    await db_session.execute(
        update(Refund).values(next_attempt_at=datetime.now(UTC) + timedelta(minutes=5))
    )
    assert await refunds.send_due(db_session, razorpay.gateway) == {
        "refunds_started": 0,
        "refunds_done": 0,
        "refunds_retry": 0,
        "refunds_failed": 0,
    }

    # Once it runs out, the refund Razorpay already has is taken over.
    await send(db_session, razorpay)

    assert len(razorpay.refunds) == 1
    assert len(razorpay.refund_requests) == 1
    assert (await refund_row(db_session)).status is R.STARTED


async def test_a_refund_made_in_razorpays_dashboard_is_taken_over(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    _, order = await cancelled_paid_order(api, db_session, razorpay)
    razorpay.refunds["rfnd_by_hand"] = {
        "id": "rfnd_by_hand",
        "payment_id": "pay_1",
        "amount": AMOUNT,
        "status": "processed",
        "key": None,
    }

    await send(db_session, razorpay)

    assert razorpay.refund_requests == []
    refund = await refund_row(db_session)
    assert (refund.status, refund.provider_refund_id) == (R.PROCESSED, "rfnd_by_hand")
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.REFUNDED


async def test_a_payment_partly_refunded_by_hand_is_left_to_a_person(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    _shop, _order = await cancelled_paid_order(api, db_session, razorpay)
    razorpay.refunds["rfnd_part"] = {
        "id": "rfnd_part",
        "payment_id": "pay_1",
        "amount": 1000,
        "status": "processed",
        "key": None,
    }

    await send(db_session, razorpay)

    assert razorpay.refund_requests == []
    refund = await refund_row(db_session)
    assert refund.status is R.FAILED
    assert "already refunded" in (refund.last_error or "")
    assert await failed_notices(db_session) == ["Automatic refund failed for order #1001"]


async def test_razorpay_refuses_a_second_refund_of_the_same_payment(
    db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    """The fake behaves like Razorpay here, which the safety above relies on."""
    await razorpay.gateway.refund_payment(
        payment_id="pay_9", amount_paise=AMOUNT, idempotency_key="a", notes={}
    )
    again = await razorpay.gateway.refund_payment(
        payment_id="pay_9", amount_paise=AMOUNT, idempotency_key="a", notes={}
    )
    assert again.id == "rfnd_fake1"
    try:
        await razorpay.gateway.refund_payment(
            payment_id="pay_9", amount_paise=AMOUNT, idempotency_key="b", notes={}
        )
    except GatewayError as exc:
        assert exc.description == "The payment has been fully refunded"
    else:
        raise AssertionError("a second refund was accepted")
    assert len(razorpay.refunds) == 1


# --- when it does not work --------------------------------------------------


async def test_a_refund_that_keeps_failing_is_handed_to_staff_who_can_try_again(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, order = await cancelled_paid_order(api, db_session, razorpay)
    razorpay.refuse_refunds = "Insufficient balance"

    for _ in range(refunds.MAX_ATTEMPTS - 1):
        assert (await send(db_session, razorpay))["refunds_retry"] == 1
    assert await failed_notices(db_session) == []
    assert (await send(db_session, razorpay))["refunds_failed"] == 1

    refund = await refund_row(db_session)
    assert (refund.status, refund.last_error) == (R.FAILED, "Razorpay: Insufficient balance")
    assert await failed_notices(db_session) == ["Automatic refund failed for order #1001"]
    # Failed means it is no longer tried by itself.
    await send(db_session, razorpay)
    assert len(razorpay.refund_requests) == refunds.MAX_ATTEMPTS

    # Plain staff may not; owners and managers may.
    path = f"{shop.admin}/orders/{order['id']}/refund/retry"
    assert (await api.post(path, headers=who(STAFF))).status_code == 403
    razorpay.refuse_refunds = None
    response = await api.post(path, headers=who(MANAGER))
    assert response.status_code == 200, response.text
    assert response.json()["refunds"][0]["status"] == "queued"
    await send(db_session, razorpay)

    assert (await refund_row(db_session)).status is R.STARTED
    assert len(razorpay.refunds) == 1
    # Nothing failed is left to try again.
    assert (await api.post(path, headers=who(MANAGER))).json()["code"] == "order.no_failed_refund"


async def test_without_razorpay_set_up_staff_are_told_to_refund_by_hand(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    _shop, _order = await cancelled_paid_order(api, db_session, razorpay)

    await make_due(db_session)
    await refunds.send_due(db_session, None)

    refund = await refund_row(db_session)
    assert refund.status is R.FAILED
    assert await failed_notices(db_session) == ["Automatic refund failed for order #1001"]
    assert razorpay.refund_requests == []


# --- by hand ----------------------------------------------------------------


async def test_refund_made_by_hand_stops_the_automatic_one(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, order = await cancelled_paid_order(api, db_session, razorpay)

    response = await api.post(f"{shop.admin}/orders/{order['id']}/refunded", headers=who(MANAGER))

    assert response.status_code == 200, response.text
    assert response.json()["payment_status"] == "refunded"
    assert (await refund_row(db_session)).status is R.MANUAL
    await send(db_session, razorpay)
    assert razorpay.refund_requests == []


async def test_refund_made_by_hand_is_refused_while_razorpay_is_refunding(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, order = await cancelled_paid_order(api, db_session, razorpay)
    await send(db_session, razorpay)

    response = await api.post(f"{shop.admin}/orders/{order['id']}/refunded", headers=who(MANAGER))

    assert response.status_code == 409
    assert response.json()["code"] == "order.refund_in_progress"
    assert (await order_row(db_session, order["id"])).payment_status is PaymentStatus.REFUND_PENDING


# --- other ways money comes back --------------------------------------------


async def test_money_that_arrives_after_cancelling_goes_back(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    shop, salt = await a_shop(db_session)
    order = await placed(api, shop, cart((salt, 2), payment_method="online"))
    provider_order_id = await opened(api, order["id"])
    await move(api, shop, order["id"], "cancelled")

    await deliver(api, razorpay, captured(provider_order_id))

    row = await order_row(db_session, order["id"])
    assert row.payment_status is PaymentStatus.REFUND_PENDING
    refund = await refund_row(db_session)
    assert (refund.reason, refund.provider_payment_id) == (RefundReason.CANCELLED, "pay_1")
    await send(db_session, razorpay)
    assert len(razorpay.refund_requests) == 1


async def test_a_cash_order_is_not_refunded_through_razorpay(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop, salt = await a_shop(db_session)
    cash = await placed(api, shop, cart((salt, 1)))
    await api.post(f"{shop.admin}/orders/{cash['id']}/payment-received", headers=who(STAFF))

    await move(api, shop, cash["id"], "cancelled")

    assert await all_refunds(db_session) == []
    assert (await order_row(db_session, cash["id"])).payment_status is (
        PaymentStatus.REFUND_PENDING
    )


async def test_refund_events_that_are_not_ours_are_ignored(
    api: AsyncClient, db_session: AsyncSession, razorpay: FakeRazorpay
) -> None:
    response = await deliver(api, razorpay, refund_event("refund.processed", "rfnd_x", "processed"))
    assert response.json()["status"] == "unknown_refund"

    # A refund event that arrives while a sender is between asking and recording
    # is left to that sender.
    _shop, _order = await cancelled_paid_order(api, db_session, razorpay)
    await db_session.execute(update(Refund).values(status=R.SENDING))
    await deliver(api, razorpay, refund_event("refund.processed", "rfnd_x", "processed"))
    refund = await refund_row(db_session)
    assert (refund.status, refund.provider_refund_id) == (R.SENDING, None)
    assert isinstance(await db_session.get(Order, refund.order_id), Order)
