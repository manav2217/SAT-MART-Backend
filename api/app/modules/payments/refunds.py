"""Giving online payments back through the provider, by itself.

When a paid online order is cancelled, or a payment arrives that is not
needed (paid twice, or paid after the order was cancelled), a `Refund` row is
queued in the same transaction. A sender then asks the provider to refund it.

The same money is never sent back twice:

- one `Refund` row per provider payment, ever (a unique column), so queueing
  again does nothing;
- always the whole payment, and the provider refuses to refund more than was
  paid;
- before every request the sender asks the provider for the payment's
  refunds, and takes over one that exists (a request that got through just
  before a crash, or a refund someone made in the provider's dashboard);
- each request carries an idempotency key, the row's id;
- the provider is called with no transaction open, after the row has been
  claimed (`SENDING`), so two senders never work on the same row.

A refund that keeps failing stops being retried (`FAILED`), and staff are told.
They can try again or refund by hand; either way the row stops it being sent
twice.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_sessionmaker
from app.core.errors import AppError
from app.modules.notifications import hooks as notify
from app.modules.orders.models import Actor, Order, OrderEvent, PaymentMethod, PaymentStatus
from app.modules.payments.gateway import (
    GatewayError,
    GatewayRefund,
    PaymentGateway,
    get_payment_gateway,
)
from app.modules.payments.models import (
    Payment,
    PaymentRecordStatus,
    Refund,
    RefundReason,
    RefundStatus,
)

logger = logging.getLogger(__name__)

R = RefundStatus
# How long a claimed refund is left alone by other senders. The provider call
# times out long before this.
CLAIM_FOR = timedelta(minutes=10)
# How often a started refund is checked until the provider says it is done.
CHECK_EVERY = timedelta(minutes=15)
MAX_ATTEMPTS = 6
# Waits after the 1st, 2nd, ... failed try.
BACKOFF = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(hours=1),
    timedelta(hours=3),
)
# Refunds the provider has not finished after this long need a person.
GIVE_UP_CHECKING_AFTER = timedelta(days=10)


# --- queueing, in the caller's transaction ----------------------------------


async def queue(
    session: AsyncSession,
    order: Order,
    *,
    provider_payment_id: str,
    amount_paise: int,
    reason: RefundReason,
) -> None:
    """Queues giving this payment back. Does nothing if it was queued before."""
    await session.execute(
        insert(Refund)
        .values(
            order_id=order.id,
            provider_payment_id=provider_payment_id,
            amount_paise=amount_paise,
            reason=reason,
        )
        .on_conflict_do_nothing(index_elements=[Refund.provider_payment_id])
    )


async def queue_for_cancelled_order(session: AsyncSession, order: Order) -> None:
    """A paid online order was cancelled: give its payment back.

    The order is already marked `refund_pending`. Without a payment on record
    to refund, staff are told to do it by hand, as before.
    """
    payments = (
        await session.scalars(
            select(Payment).where(
                Payment.order_id == order.id,
                Payment.status == PaymentRecordStatus.PAID,
                Payment.provider_payment_id.is_not(None),
            )
        )
    ).all()
    if order.payment_method is not PaymentMethod.ONLINE or not payments:
        notify.refund_needed(session, order)
        return
    for payment in payments:
        assert payment.provider_payment_id is not None  # noqa: S101 - filtered above
        await queue(
            session,
            order,
            provider_payment_id=payment.provider_payment_id,
            amount_paise=payment.amount_paise,
            reason=RefundReason.CANCELLED,
        )


# --- staff ------------------------------------------------------------------


async def for_order(session: AsyncSession, order_id: UUID) -> list[Refund]:
    return list(
        await session.scalars(
            select(Refund).where(Refund.order_id == order_id).order_by(Refund.created_at)
        )
    )


async def before_manual_refund(session: AsyncSession, order: Order) -> None:
    """Staff are about to record that they refunded by hand: stop the automatic one.

    Refused while the provider may be refunding it already.
    """
    rows = await session.scalars(
        select(Refund)
        .where(Refund.order_id == order.id, Refund.reason == RefundReason.CANCELLED)
        .with_for_update()
    )
    for refund in rows:
        if refund.status in (R.SENDING, R.STARTED, R.PROCESSED):
            raise AppError(
                409,
                "order.refund_in_progress",
                "The money is already being refunded automatically",
                "Wait for it to finish; the order shows when it is done.",
            )
        if refund.status in (R.QUEUED, R.FAILED):
            refund.status = R.MANUAL
            refund.last_error = None


async def retry(session: AsyncSession, order: Order, *, user_id: UUID) -> None:
    """Staff ask for a failed automatic refund to be tried again."""
    rows = list(
        await session.scalars(
            select(Refund)
            .where(Refund.order_id == order.id, Refund.status == R.FAILED)
            .with_for_update()
        )
    )
    if not rows:
        raise AppError(409, "order.no_failed_refund", "There is no failed refund to try again")
    now = datetime.now(UTC)
    for refund in rows:
        refund.status = R.QUEUED
        refund.attempts = 0
        refund.next_attempt_at = now
        refund.last_error = None
    _note(session, order, "Refund tried again", user_id=user_id)


# --- sending ----------------------------------------------------------------


@dataclass(frozen=True)
class _Work:
    refund_id: UUID
    provider_payment_id: str
    amount_paise: int
    # Set: only check how this refund is going.
    provider_refund_id: str | None


@dataclass(frozen=True)
class _Result:
    remote: GatewayRefund | None = None
    error: str | None = None
    # The payment was partly refunded some other way: a person must decide.
    needs_person: bool = False


async def send_due(
    session: AsyncSession,
    gateway: PaymentGateway | None,
    *,
    now: datetime | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """Sends due refunds and checks started ones. Returns counts for the log.

    Like notification delivery, in three steps so no transaction or row lock
    is held while the provider is called: claim and commit, call, record and
    commit.
    """
    now = now or datetime.now(UTC)
    counts = {"refunds_started": 0, "refunds_done": 0, "refunds_retry": 0, "refunds_failed": 0}

    rows = await session.scalars(
        select(Refund)
        .where(
            Refund.status.in_((R.QUEUED, R.SENDING, R.STARTED)),
            Refund.next_attempt_at <= now,
        )
        .order_by(Refund.next_attempt_at, Refund.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    work: list[_Work] = []
    for refund in rows:
        if gateway is None:
            await _fail(session, refund, "Online payment is not set up on the server")
            counts["refunds_failed"] += 1
            continue
        checking = refund.status is R.STARTED and refund.provider_refund_id is not None
        if not checking:
            refund.status = R.SENDING
            refund.attempts += 1
        work.append(
            _Work(
                refund.id,
                refund.provider_payment_id,
                refund.amount_paise,
                refund.provider_refund_id if checking else None,
            )
        )
        refund.next_attempt_at = now + CLAIM_FOR
    await session.commit()
    if gateway is None or not work:
        return counts

    results = [(item, await _call(gateway, item)) for item in work]

    for item, result in results:
        refund = await session.get(Refund, item.refund_id, with_for_update=True)
        if refund is None:
            continue
        before = refund.status
        if result.remote is not None:
            await _apply(session, refund, result.remote, now=now)
        elif result.needs_person:
            await _fail(session, refund, result.error or "Partly refunded already")
        elif item.provider_refund_id is not None:
            # Could not check a started refund: look again later.
            refund.next_attempt_at = now + CHECK_EVERY
            if now - refund.created_at > GIVE_UP_CHECKING_AFTER:
                await _fail(session, refund, "The provider has not finished this refund")
        elif refund.status is R.SENDING:
            refund.last_error = (result.error or "")[:300]
            if refund.attempts >= MAX_ATTEMPTS:
                await _fail(session, refund, result.error or "The refund could not be made")
            else:
                refund.status = R.QUEUED
                refund.next_attempt_at = now + BACKOFF[min(refund.attempts, len(BACKOFF)) - 1]
                counts["refunds_retry"] += 1
        after = refund.status
        if after is not before:
            if after is R.STARTED:
                counts["refunds_started"] += 1
            elif after is R.PROCESSED:
                counts["refunds_done"] += 1
            elif after is R.FAILED:
                counts["refunds_failed"] += 1
    await session.commit()
    return counts


async def _call(gateway: PaymentGateway, item: _Work) -> _Result:
    try:
        if item.provider_refund_id is not None:
            return _Result(remote=await gateway.get_refund(refund_id=item.provider_refund_id))
        # First ask: an earlier request may have got through, or someone may
        # have refunded in the provider's dashboard.
        existing = [
            r
            for r in await gateway.list_refunds(payment_id=item.provider_payment_id)
            if r.status != "failed"
        ]
        if existing:
            whole = [r for r in existing if r.amount_paise >= item.amount_paise]
            if whole:
                return _Result(remote=whole[0])
            return _Result(
                error="Part of this payment was already refunded in Razorpay. "
                "Check there and finish the refund by hand.",
                needs_person=True,
            )
        refund = await gateway.refund_payment(
            payment_id=item.provider_payment_id,
            amount_paise=item.amount_paise,
            idempotency_key=str(item.refund_id),
            notes={"refund_id": str(item.refund_id)},
        )
        return _Result(remote=refund)
    except GatewayError as exc:
        logger.warning("refund %s: %s", item.refund_id, exc)
        why = f"Razorpay: {exc.description}" if exc.description else str(exc)
        return _Result(error=why)


async def _apply(
    session: AsyncSession, refund: Refund, remote: GatewayRefund, *, now: datetime
) -> None:
    """Takes the provider's word for how a refund is going. Never moves backwards."""
    if refund.status in (R.PROCESSED, R.MANUAL):
        return
    refund.provider_refund_id = remote.id
    refund.last_error = None
    if remote.status == "processed":
        refund.status = R.PROCESSED
        order = await session.get(Order, refund.order_id, with_for_update=True)
        if order is not None:
            if (
                refund.reason is RefundReason.CANCELLED
                and order.payment_status is PaymentStatus.REFUND_PENDING
            ):
                order.payment_status = PaymentStatus.REFUNDED
            _note(session, order, f"Refund of ₹{refund.amount_paise / 100:g} sent back by Razorpay")
    elif remote.status == "failed":
        await _fail(session, refund, "Razorpay could not make the refund")
    else:
        if refund.status is not R.STARTED:
            order = await session.get(Order, refund.order_id)
            if order is not None:
                _note(session, order, "Refund started in Razorpay")
        refund.status = R.STARTED
        refund.next_attempt_at = now + CHECK_EVERY


async def _fail(session: AsyncSession, refund: Refund, why: str) -> None:
    refund.status = R.FAILED
    refund.last_error = why[:300]
    order = await session.get(Order, refund.order_id)
    if order is not None:
        logger.error("automatic refund for order %s failed: %s", order.id, why)
        notify.refund_needed(session, order, auto_failed=why)


def _note(session: AsyncSession, order: Order, note: str, *, user_id: UUID | None = None) -> None:
    session.add(
        OrderEvent(
            order_id=order.id,
            from_status=order.status,
            to_status=order.status,
            actor=Actor.STAFF if user_id else Actor.SYSTEM,
            actor_user_id=user_id,
            note=note,
        )
    )


# --- the provider's events --------------------------------------------------


async def apply_event(session: AsyncSession, entity: dict[str, object]) -> bool:
    """A `refund.*` webhook. False: not a refund this API knows."""
    payment_id = entity.get("payment_id")
    refund_id = entity.get("id")
    amount = entity.get("amount")
    if not isinstance(payment_id, str) or not isinstance(refund_id, str):
        return False
    refund = await session.scalar(
        select(Refund).where(Refund.provider_payment_id == payment_id).with_for_update()
    )
    if refund is None:
        return False
    if refund.provider_refund_id not in (None, refund_id):
        # Another refund of the same payment, made by hand: not this one.
        return True
    if refund.provider_refund_id is None and refund.status is R.SENDING:
        # A sender is between asking and recording; it will record this itself.
        return True
    remote = GatewayRefund(
        id=refund_id,
        payment_id=payment_id,
        amount_paise=amount if isinstance(amount, int) else refund.amount_paise,
        status=str(entity.get("status") or "pending"),
    )
    if refund.provider_refund_id is None and remote.amount_paise < refund.amount_paise:
        # Part of it refunded in the dashboard: not something to take over.
        return True
    await _apply(session, refund, remote, now=datetime.now(UTC))
    return True


# --- right after a request --------------------------------------------------

# Keeps running sends from being garbage-collected.
_running: set[asyncio.Task[None]] = set()


async def _send_now(gateway: PaymentGateway) -> None:
    try:
        async with get_sessionmaker()() as session:
            await send_due(session, gateway)
    except Exception:
        logger.exception("could not send refunds; the scheduled job will retry")


async def refund_soon(
    gateway: Annotated[PaymentGateway | None, Depends(get_payment_gateway)],
) -> AsyncIterator[None]:
    """Route dependency, like notifications' `deliver_soon`: after the request's
    commit, sends what was queued. Best effort; the every-minute job is what
    guarantees it."""
    yield
    if gateway is None:
        return
    task = asyncio.create_task(_send_now(gateway))
    _running.add(task)
    task.add_done_callback(_running.discard)
