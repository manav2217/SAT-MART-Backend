"""Orders, as the shop's staff see and move them, and the delivery screen."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import not_found
from app.core.pagination import Page
from app.modules.notifications.kick import deliver_soon
from app.modules.orders import repository, service
from app.modules.orders.models import Fulfillment, Order, OrderStatus, PaymentStatus
from app.modules.orders.router import order_out
from app.modules.orders.schemas import (
    DeliveryActionIn,
    OrderEventOut,
    OrderOut,
    RefundOut,
    StaffOrderOut,
    StaffOrderSummary,
    StatusChange,
)
from app.modules.payments import refunds
from app.modules.shop.context import StaffContext, require
from app.modules.shop.permissions import Permission

router = APIRouter(prefix="/admin", tags=["orders (staff)"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
Reader = Annotated[StaffContext, Depends(require(Permission.ORDERS_READ))]
Manager = Annotated[StaffContext, Depends(require(Permission.ORDERS_MANAGE))]
Refunder = Annotated[StaffContext, Depends(require(Permission.ORDERS_REFUND))]
Deliverer = Annotated[StaffContext, Depends(require(Permission.DELIVERIES))]
# Listed first on a route, so it finishes last: after the change is saved.
Announce = Depends(deliver_soon)
# The same for refunds the change queued.
RefundSoon = Depends(refunds.refund_soon)
MAX_DELIVERIES = 200


async def _staff_order_out(session: AsyncSession, order: Order) -> StaffOrderOut:
    events = await repository.list_events(session, order.id)
    return StaffOrderOut(
        **(await order_out(session, order)).model_dump(),
        history=[OrderEventOut.model_validate(event) for event in events],
        refunds=[RefundOut.model_validate(r) for r in await refunds.for_order(session, order.id)],
    )


@router.get("/orders")
async def list_orders(
    _: Reader,
    session: Session,
    status: Annotated[list[OrderStatus] | None, Query()] = None,
    fulfillment: Fulfillment | None = None,
    payment_status: PaymentStatus | None = None,
    q: Annotated[
        str | None, Query(max_length=100, description="Order number, phone or customer name")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: UUID | None = None,
) -> Page[StaffOrderSummary]:
    """The shop's orders, newest first.

    Orders still waiting for an online payment are left out unless
    `status=pending_payment` is asked for: they are not the shop's to act on yet.
    """
    rows = list(
        await repository.list_orders(
            session,
            statuses=status or [],
            fulfillment=fulfillment,
            payment_status=payment_status,
            search=q.strip() if q and q.strip() else None,
            before=cursor,
            limit=limit,
        )
    )
    return Page(
        items=[StaffOrderSummary.model_validate(order) for order in rows[:limit]],
        next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None,
    )


@router.get("/orders/{order_id}")
async def read_order(_: Reader, order_id: UUID, session: Session) -> StaffOrderOut:
    """One order with its lines and its history."""
    order = await repository.get_order(session, order_id)
    if order is None:
        raise not_found("order")
    return await _staff_order_out(session, order)


@router.post("/orders/{order_id}/status", dependencies=[Announce, RefundSoon])
async def change_order_status(
    context: Manager, order_id: UUID, change: StatusChange, session: Session
) -> StaffOrderOut:
    """Moves the order one step on, or cancels it.

    placed → confirmed → packed → out_for_delivery or ready_for_pickup → completed.
    Cancelling frees the order's stock. If it was paid online, the payment is
    refunded through Razorpay by itself (see `refunds`); paid in cash, a refund
    becomes due.
    """
    order = await service.staff_set_status(
        session, order_id, change.status, user_id=context.user_id, note=change.note
    )
    return await _staff_order_out(session, order)


@router.post("/orders/{order_id}/payment-received")
async def record_cash_received(context: Manager, order_id: UUID, session: Session) -> StaffOrderOut:
    """Records that a cash order was paid."""
    order = await service.staff_cash_received(session, order_id, user_id=context.user_id)
    return await _staff_order_out(session, order)


@router.post("/orders/{order_id}/refunded")
async def record_refund_made(context: Refunder, order_id: UUID, session: Session) -> StaffOrderOut:
    """Records that the customer got their money back by hand (cash, or the
    provider's dashboard). Stops an automatic refund that has not started;
    refused while one is under way."""
    order = await service.staff_mark_refunded(session, order_id, user_id=context.user_id)
    return await _staff_order_out(session, order)


@router.post("/orders/{order_id}/refund/retry", dependencies=[RefundSoon])
async def retry_refund(context: Refunder, order_id: UUID, session: Session) -> StaffOrderOut:
    """Tries a failed automatic refund again."""
    order = await repository.get_order(session, order_id, lock=True)
    if order is None:
        raise not_found("order")
    await refunds.retry(session, order, user_id=context.user_id)
    await session.flush()
    return await _staff_order_out(session, order)


# --- the delivery screen ----------------------------------------------------


@router.get("/deliveries")
async def list_deliveries(_: Deliverer, session: Session) -> list[OrderOut]:
    """Home-delivery orders that are packed, on their way, or delivered in the last day."""
    orders = await repository.list_deliveries(session, MAX_DELIVERIES)
    return [await order_out(session, order) for order in orders]


@router.post("/deliveries/{order_id}", dependencies=[Announce])
async def act_on_delivery(
    context: Deliverer, order_id: UUID, data: DeliveryActionIn, session: Session
) -> OrderOut:
    """`out_for_delivery`, `delivered`, or `cash_received`. Safe to send twice."""
    order = await service.delivery_action(session, order_id, data.action, user_id=context.user_id)
    return await order_out(session, order)
