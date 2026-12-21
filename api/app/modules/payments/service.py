"""Payment rules.

Money is confirmed in two ways, and both end in `mark_paid`:
- the app sends the provider's signed result right after checkout (fast), and
- the provider calls our webhook (reliable, even if the app was closed).
Either may arrive first, or twice; the outcome is the same.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, not_found
from app.modules.identity.models import User
from app.modules.orders import repository as order_repository
from app.modules.orders import service as order_service
from app.modules.orders.models import Actor, Order, OrderStatus, PaymentMethod, PaymentStatus
from app.modules.payments import refunds
from app.modules.payments.gateway import GatewayError, PaymentGateway
from app.modules.payments.models import Payment, PaymentRecordStatus, RefundReason

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Checkout:
    """What the app hands to the provider's checkout screen."""

    key_id: str
    provider_order_id: str
    amount_paise: int
    currency: str
    contact: str | None
    email: str | None


def _conflict(code: str, title: str, detail: str | None = None) -> AppError:
    return AppError(409, code, title, detail)


def _checkout(gateway: PaymentGateway, payment: Payment, user: User) -> Checkout:
    return Checkout(
        key_id=gateway.key_id,
        provider_order_id=payment.provider_order_id,
        amount_paise=payment.amount_paise,
        currency="INR",
        contact=to_e164_india(user.phone),
        email=user.email,
    )


def to_e164_india(phone: str | None) -> str | None:
    """+919999999999, the only form the provider's checkout accepts as a prefill."""
    digits = "".join(ch for ch in phone or "" if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return f"+91{digits}" if len(digits) == 10 and digits[0] in "6789" else None


def _check_payable(order: Order | None) -> Order:
    if order is None:
        raise not_found("order")
    if order.payment_method is not PaymentMethod.ONLINE:
        raise _conflict("payment.not_online", "This order is paid in cash")
    if order.payment_status is PaymentStatus.PAID:
        raise _conflict("payment.already_paid", "This order is already paid")
    if order.status is not OrderStatus.PENDING_PAYMENT:
        raise _conflict("payment.order_closed", "This order can no longer be paid for")
    if order.payment_expires_at is not None and order.payment_expires_at <= datetime.now(UTC):
        raise _conflict(
            "payment.window_closed",
            "The time to pay for this order has run out",
            "Please place the order again.",
        )
    return order


async def _open_payment(session: AsyncSession, order_id: UUID) -> Payment | None:
    return await session.scalar(
        select(Payment)
        .where(Payment.order_id == order_id, Payment.status == PaymentRecordStatus.CREATED)
        .order_by(Payment.id.desc())
        .limit(1)
    )


async def start_payment(
    session: AsyncSession, gateway: PaymentGateway, user: User, order_id: UUID, *, receipt: str
) -> Checkout:
    """Opens a payment with the provider. Asking again returns the same one."""
    order = _check_payable(
        await order_repository.get_own_order(session, user_id=user.id, order_id=order_id)
    )
    existing = await _open_payment(session, order.id)
    if existing is not None:
        return _checkout(gateway, existing, user)

    # The provider is called before any row is locked, so a slow provider
    # never holds up other requests.
    try:
        created = await gateway.create_order(
            amount_paise=order.total_paise, receipt=receipt, notes={"order_id": str(order.id)}
        )
    except GatewayError as exc:
        logger.error("payment provider failed: %s", exc)
        raise AppError(
            502,
            "payment.provider_unavailable",
            "Online payment could not be started",
            "Try again, or choose cash on delivery.",
        ) from exc
    if created.amount_paise != order.total_paise:
        logger.error("payment provider opened an order for the wrong amount")
        raise AppError(502, "payment.provider_unavailable", "Online payment could not be started")

    # Two requests may have got here together: the first to lock the order wins.
    order = _check_payable(
        await order_repository.get_own_order(session, user_id=user.id, order_id=order_id, lock=True)
    )
    existing = await _open_payment(session, order.id)
    if existing is not None:
        return _checkout(gateway, existing, user)

    payment = Payment(
        order_id=order.id,
        provider_order_id=created.id,
        amount_paise=order.total_paise,
    )
    session.add(payment)
    await session.flush()
    return _checkout(gateway, payment, user)


async def confirm_from_app(
    session: AsyncSession,
    gateway: PaymentGateway,
    user: User,
    order_id: UUID,
    *,
    provider_order_id: str,
    provider_payment_id: str,
    signature: str,
) -> Order:
    order = await order_repository.get_own_order(session, user_id=user.id, order_id=order_id)
    if order is None:
        raise not_found("order")
    payment = await session.scalar(
        select(Payment).where(
            Payment.provider_order_id == provider_order_id, Payment.order_id == order.id
        )
    )
    if payment is None:
        raise AppError(422, "payment.mismatch", "The payment does not match the order")
    if not gateway.payment_signature_is_valid(
        provider_order_id=provider_order_id,
        provider_payment_id=provider_payment_id,
        signature=signature,
    ):
        raise AppError(422, "payment.verification_failed", "Payment verification failed")

    await mark_paid(
        session,
        provider_order_id=provider_order_id,
        provider_payment_id=provider_payment_id,
        raw={"source": "app", "provider_payment_id": provider_payment_id},
    )
    await session.refresh(order)
    return order


async def _lock_payment(session: AsyncSession, provider_order_id: str) -> Payment | None:
    return await session.scalar(
        select(Payment)
        .where(Payment.provider_order_id == provider_order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def mark_paid(
    session: AsyncSession,
    *,
    provider_order_id: str,
    provider_payment_id: str,
    raw: dict[str, Any],
    amount_paise: int | None = None,
) -> bool:
    """Records that the provider received the money. False: not one of our payments.

    Safe to call any number of times for the same payment.
    """
    payment = await _lock_payment(session, provider_order_id)
    if payment is None:
        return False
    if amount_paise is not None and amount_paise != payment.amount_paise:
        # Never treat an order as paid on the strength of a different amount.
        logger.error("payment amount mismatch for order %s", payment.order_id)
        return True
    if payment.status is PaymentRecordStatus.PAID:
        if payment.provider_payment_id not in (None, provider_payment_id):
            # Two attempts on one provider order both took the money (a bank
            # that confirmed late). Told once: the provider repeats its events.
            order = await order_repository.lock_order(session, payment.order_id)
            assert order is not None  # noqa: S101 - payments.order_id is a foreign key
            raw_so_far = payment.raw or {}
            extra: list[str] = raw_so_far.get("extra_payments", [])
            if provider_payment_id not in extra:
                logger.error("second payment received for order %s", order.id)
                payment.raw = {**raw_so_far, "extra_payments": [*extra, provider_payment_id]}
                await _refund_extra(session, order, provider_payment_id, amount_paise, payment)
                await session.flush()
        return True

    order = await order_repository.lock_order(session, payment.order_id)
    assert order is not None  # noqa: S101 - payments.order_id is a foreign key
    payment.status = PaymentRecordStatus.PAID
    payment.provider_payment_id = provider_payment_id
    payment.raw = raw

    if order.payment_status is PaymentStatus.PAID:
        # A second payment for an order already paid: that money goes back.
        # The order stays paid.
        logger.error("second payment received for order %s", order.id)
        await _refund_extra(session, order, provider_payment_id, amount_paise, payment)
    elif order.status is OrderStatus.PENDING_PAYMENT:
        order.payment_status = PaymentStatus.PAID
        await order_service.transition(
            session, order, OrderStatus.PLACED, actor=Actor.SYSTEM, note="Payment received"
        )
    elif order.status is OrderStatus.CANCELLED:
        # The money arrived after the order was cancelled or ran out of time.
        # The order stays cancelled (its stock may be gone); the money goes back.
        order.payment_status = PaymentStatus.REFUND_PENDING
        await refunds.queue_for_cancelled_order(session, order)
    else:
        order.payment_status = PaymentStatus.PAID
    await session.flush()
    return True


async def _refund_extra(
    session: AsyncSession,
    order: Order,
    provider_payment_id: str,
    amount_paise: int | None,
    payment: Payment,
) -> None:
    """Gives back a second payment for an order already paid."""
    await refunds.queue(
        session,
        order,
        provider_payment_id=provider_payment_id,
        amount_paise=amount_paise or payment.amount_paise,
        reason=RefundReason.PAID_TWICE,
    )


async def mark_failed(
    session: AsyncSession, *, provider_order_id: str, provider_payment_id: str, raw: dict[str, Any]
) -> bool:
    """Records a failed attempt. The customer may try again until the order expires.

    The payment stays open: trying again reuses the same provider order, which
    the provider lets be paid at most once. Opening a new one for each attempt
    would let a slow first attempt and a retry both take the money.
    """
    payment = await _lock_payment(session, provider_order_id)
    if payment is None:
        return False
    if payment.status is PaymentRecordStatus.PAID:
        return True
    order = await order_repository.lock_order(session, payment.order_id)
    assert order is not None  # noqa: S101
    payment.provider_payment_id = provider_payment_id
    payment.raw = raw
    if order.payment_status is PaymentStatus.PENDING:
        order.payment_status = PaymentStatus.FAILED
    await session.flush()
    return True


async def handle_webhook(session: AsyncSession, event: dict[str, Any]) -> str:
    """Applies one provider event. Returns what was done, for the log."""
    name = event.get("event")
    if isinstance(name, str) and name.startswith("refund."):
        refund = _dig(event, "payload", "refund", "entity")
        if not isinstance(refund.get("id"), str) or not isinstance(refund.get("payment_id"), str):
            return "ignored"
        known = await refunds.apply_event(session, refund)
        return "applied" if known else "unknown_refund"
    entity = _dig(event, "payload", "payment", "entity")
    provider_order_id = entity.get("order_id")
    provider_payment_id = entity.get("id")
    if not isinstance(provider_order_id, str) or not isinstance(provider_payment_id, str):
        return "ignored"

    if name in ("payment.captured", "order.paid"):
        amount = entity.get("amount")
        known = await mark_paid(
            session,
            provider_order_id=provider_order_id,
            provider_payment_id=provider_payment_id,
            raw=event,
            amount_paise=amount if isinstance(amount, int) else None,
        )
    elif name == "payment.failed":
        known = await mark_failed(
            session,
            provider_order_id=provider_order_id,
            provider_payment_id=provider_payment_id,
            raw=event,
        )
    else:
        return "ignored"
    # Payments this API did not open (another app on the same account) are not ours.
    return "applied" if known else "unknown_payment"


def _dig(data: dict[str, Any], *path: str) -> dict[str, Any]:
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return {}
        current = current.get(key)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return current if isinstance(current, dict) else {}  # pyright: ignore[reportUnknownVariableType]
