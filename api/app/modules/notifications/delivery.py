"""Delivers queued announcements as push notifications.

Each queued event is tried until it works, with a growing wait between tries,
and given up on after `MAX_ATTEMPTS`. One device refusing a message is not a
failure; the push service being unreachable is.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications import hooks, messages
from app.modules.notifications.messages import Message
from app.modules.notifications.models import DeviceApp, DeviceToken, OutboxEvent
from app.modules.notifications.push import PushError, PushSender
from app.modules.orders.models import Actor, Order, OrderStatus
from app.modules.tenancy.models import Membership, Store
from app.modules.tenancy.permissions import Role

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 6
ADMIN_ROLES = (Role.OWNER, Role.MANAGER, Role.STAFF)


def _wait_before(attempt: int) -> timedelta:
    """1, 2, 4, 8, 16 minutes."""
    return timedelta(minutes=2 ** (attempt - 1))


async def _customer_tokens(session: AsyncSession, user_id: UUID) -> list[str]:
    rows = await session.scalars(
        select(DeviceToken.token).where(
            DeviceToken.user_id == user_id, DeviceToken.app == DeviceApp.CUSTOMER
        )
    )
    return list(rows)


async def _staff_tokens(session: AsyncSession, order: Order, roles: Sequence[Role]) -> list[str]:
    """Dashboard devices of this store's staff with one of the roles."""
    rows = await session.scalars(
        select(DeviceToken.token)
        .join(Membership, Membership.user_id == DeviceToken.user_id)
        .where(
            DeviceToken.app == DeviceApp.DASHBOARD,
            Membership.tenant_id == order.tenant_id,
            Membership.store_id == order.store_id,
            Membership.role.in_(roles),
        )
        .distinct()
    )
    return list(rows)


async def _jobs(session: AsyncSession, event: OutboxEvent) -> list[tuple[list[str], Message, bool]]:
    """(devices, message, is for the dashboard) for each audience of the event."""
    payload: dict[str, Any] = event.payload
    order = await session.get(Order, UUID(str(payload["order_id"])))
    if order is None:
        return []
    admins = await _staff_tokens(session, order, ADMIN_ROLES)

    if event.kind == hooks.REFUND_NEEDED:
        paid_twice = payload.get("paid_twice")
        message = messages.refund_needed(
            order, paid_twice=paid_twice if isinstance(paid_twice, str) else None
        )
        return [(admins, message, True)]
    if event.kind != hooks.ORDER_STATUS_CHANGED:
        return []

    status = OrderStatus(payload["status"])
    previous = OrderStatus(payload["previous"]) if payload.get("previous") else None
    actor = Actor(payload.get("actor", Actor.SYSTEM.value))
    store = await session.get(Store, order.store_id)
    jobs: list[tuple[list[str], Message, bool]] = []

    customer = messages.for_customer(order, status, store.name if store else "the store")
    # No push to the customer about a cancellation they made themselves.
    if customer is not None and not (status is OrderStatus.CANCELLED and actor is Actor.CUSTOMER):
        jobs.append((await _customer_tokens(session, order.user_id), customer, False))
    staff = messages.for_staff(order, previous, status, actor)
    if staff is not None:
        jobs.append((admins, staff, True))
    riders = messages.for_delivery(order, previous, status)
    if riders is not None:
        jobs.append((await _staff_tokens(session, order, (Role.DELIVERY,)), riders, True))
    return jobs


async def deliver_pending(
    session: AsyncSession,
    sender: PushSender | None,
    *,
    dashboard_url: str | None = None,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, int]:
    """Sends what is due. Returns counts for the log."""
    now = now or datetime.now(UTC)
    events = await session.scalars(
        select(OutboxEvent)
        .where(OutboxEvent.done_at.is_(None), OutboxEvent.next_attempt_at <= now)
        .order_by(OutboxEvent.next_attempt_at, OutboxEvent.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    counts = {"events": 0, "sent": 0, "removed_devices": 0, "retry": 0, "gave_up": 0}

    for event in events:
        counts["events"] += 1
        if sender is None:
            event.done_at = now
            event.last_error = "push is not set up"
            continue
        try:
            dead: list[str] = []
            for tokens, message, for_dashboard in await _jobs(session, event):
                link = dashboard_url if for_dashboard else None
                for result in await sender.send(tokens, message, link=link):
                    if result.ok:
                        counts["sent"] += 1
                    elif result.dead:
                        dead.append(result.token)
                    else:
                        logger.warning("push to one device failed: %s", result.error)
            if dead:
                await session.execute(delete(DeviceToken).where(DeviceToken.token.in_(dead)))
                counts["removed_devices"] += len(dead)
            event.done_at = now
            event.last_error = None
        except PushError as exc:
            event.attempts += 1
            event.last_error = str(exc)[:300]
            if event.attempts >= MAX_ATTEMPTS:
                event.done_at = now
                counts["gave_up"] += 1
                logger.error("gave up on notification %s: %s", event.id, exc)
            else:
                event.next_attempt_at = now + _wait_before(event.attempts)
                counts["retry"] += 1
    await session.flush()
    return counts


async def delete_delivered(session: AsyncSession, *, older_than: timedelta) -> int:
    result = await session.execute(
        delete(OutboxEvent)
        .where(OutboxEvent.done_at < datetime.now(UTC) - older_than)
        .returning(OutboxEvent.id)
    )
    return len(result.all())
