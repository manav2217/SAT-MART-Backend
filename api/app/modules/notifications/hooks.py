"""What the order and payment code calls when something worth announcing happens.

Everything here only writes rows, in the caller's transaction: the dashboard's
list is complete, and a push is queued, exactly when the change is saved.
Sending the push happens later, in `delivery.py`.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications import messages
from app.modules.notifications.models import OutboxEvent, StaffNotice, StaffNoticeKind
from app.modules.orders.models import Actor, Order, OrderStatus

ORDER_STATUS_CHANGED = "order.status_changed"
REFUND_NEEDED = "order.refund_needed"


def _notice(order: Order, kind: StaffNoticeKind, message: messages.Message) -> StaffNotice:
    return StaffNotice(
        kind=kind,
        order_id=order.id,
        title=message.title,
        body=message.body,
    )


def order_status_changed(
    session: AsyncSession, order: Order, previous: OrderStatus | None, actor: Actor
) -> None:
    status = order.status
    # An unpaid online order is not news yet; it is announced when it is placed.
    if status is OrderStatus.PENDING_PAYMENT:
        return
    staff = messages.for_staff(order, previous, status, actor)
    if staff is not None:
        kind = (
            StaffNoticeKind.NEW_ORDER
            if messages.is_new_order(previous, status)
            else StaffNoticeKind.CANCELLED
        )
        session.add(_notice(order, kind, staff))
    session.add(
        OutboxEvent(
            kind=ORDER_STATUS_CHANGED,
            payload={
                "order_id": str(order.id),
                "previous": previous.value if previous else None,
                "status": status.value,
                "actor": actor.value,
            },
        )
    )


def refund_needed(
    session: AsyncSession,
    order: Order,
    *,
    paid_twice: str | None = None,
    auto_failed: str | None = None,
) -> None:
    """Staff must refund by hand: there is no automatic refund, or it failed."""
    message = messages.refund_needed(order, paid_twice=paid_twice, auto_failed=auto_failed)
    session.add(_notice(order, StaffNoticeKind.REFUND_NEEDED, message))
    payload = (
        {"order_id": str(order.id)}
        | ({"paid_twice": paid_twice} if paid_twice else {})
        | ({"auto_failed": auto_failed} if auto_failed else {})
    )
    session.add(OutboxEvent(kind=REFUND_NEEDED, payload=payload))
