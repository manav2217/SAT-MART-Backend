"""Orders, as the store's staff see and move them, and the delivery screen."""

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
    StaffOrderOut,
    StaffOrderSummary,
    StatusChange,
)
from app.modules.tenancy.context import StoreContext, require
from app.modules.tenancy.permissions import Permission

router = APIRouter(prefix="/admin/stores/{store_id}", tags=["orders (staff)"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
Reader = Annotated[StoreContext, Depends(require(Permission.ORDERS_READ))]
Manager = Annotated[StoreContext, Depends(require(Permission.ORDERS_MANAGE))]
Refunder = Annotated[StoreContext, Depends(require(Permission.ORDERS_REFUND))]
Deliverer = Annotated[StoreContext, Depends(require(Permission.DELIVERIES))]
# Listed first on a route, so it finishes last: after the change is saved.
Announce = Depends(deliver_soon)
MAX_DELIVERIES = 200


async def _staff_order_out(session: AsyncSession, order: Order) -> StaffOrderOut:
    events = await repository.list_events(session, order.id)
    return StaffOrderOut(
        **(await order_out(session, order)).model_dump(),
        history=[OrderEventOut.model_validate(event) for event in events],
    )


@router.get("/orders")
async def list_orders(
    context: Reader,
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
    """The store's orders, newest first.

    Orders still waiting for an online payment are left out unless
    `status=pending_payment` is asked for: they are not the store's to act on yet.
    """
    rows = list(
        await repository.list_store_orders(
            session,
            context,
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
async def read_order(context: Reader, order_id: UUID, session: Session) -> StaffOrderOut:
    """One order with its lines and its history."""
    order = await repository.get_store_order(session, context, order_id)
    if order is None:
        raise not_found("order")
    return await _staff_order_out(session, order)


@router.post("/orders/{order_id}/status", dependencies=[Announce])
async def change_order_status(
    context: Manager, order_id: UUID, change: StatusChange, session: Session
) -> StaffOrderOut:
    """Moves the order one step on, or cancels it.

    placed → confirmed → packed → out_for_delivery or ready_for_pickup → completed.
    Cancelling frees the order's stock; if it was paid, a refund becomes due.
    """
    order = await service.staff_set_status(
        session, context, order_id, change.status, user_id=context.user_id, note=change.note
    )
    return await _staff_order_out(session, order)


@router.post("/orders/{order_id}/payment-received")
async def record_cash_received(context: Manager, order_id: UUID, session: Session) -> StaffOrderOut:
    """Records that a cash order was paid."""
    order = await service.staff_cash_received(session, context, order_id, user_id=context.user_id)
    return await _staff_order_out(session, order)


@router.post("/orders/{order_id}/refunded")
async def record_refund_made(context: Refunder, order_id: UUID, session: Session) -> StaffOrderOut:
    """Records that the customer got their money back.

    The refund itself is made in the payment provider's dashboard (or in cash).
    """
    order = await service.staff_mark_refunded(session, context, order_id, user_id=context.user_id)
    return await _staff_order_out(session, order)


# --- the delivery screen ----------------------------------------------------


@router.get("/deliveries")
async def list_deliveries(context: Deliverer, session: Session) -> list[OrderOut]:
    """Home-delivery orders that are packed, on their way, or delivered in the last day."""
    orders = await repository.list_deliveries(session, context, MAX_DELIVERIES)
    return [await order_out(session, order) for order in orders]


@router.post("/deliveries/{order_id}", dependencies=[Announce])
async def act_on_delivery(
    context: Deliverer, order_id: UUID, data: DeliveryActionIn, session: Session
) -> OrderOut:
    """`out_for_delivery`, `delivered`, or `cash_received`. Safe to send twice."""
    order = await service.delivery_action(
        session, context, order_id, data.action, user_id=context.user_id
    )
    return await order_out(session, order)
