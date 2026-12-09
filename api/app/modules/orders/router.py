"""Orders, as the customer sees them. The staff side is in `admin.py`."""

import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, not_found
from app.core.pagination import Page
from app.modules.identity.deps import CurrentUser
from app.modules.notifications.kick import deliver_soon
from app.modules.orders import repository, service
from app.modules.orders.models import Order
from app.modules.orders.schemas import OrderCreate, OrderLineOut, OrderOut, OrderSummary
from app.modules.payments.gateway import PaymentGateway, get_payment_gateway
from app.modules.tenancy.context import PublicStore, get_public_store

router = APIRouter(tags=["orders"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")


async def order_out(session: AsyncSession, order: Order) -> OrderOut:
    lines = await repository.list_lines(session, order.id)
    return OrderOut(
        **OrderSummary.model_validate(order).model_dump(),
        subtotal_paise=order.subtotal_paise,
        delivery_fee_paise=order.delivery_fee_paise,
        address=order.address,
        customer_name=order.customer_name,
        customer_phone=order.customer_phone,
        notes=order.notes,
        payment_expires_at=order.payment_expires_at,
        items=[OrderLineOut.model_validate(line) for line in lines],
    )


@router.post(
    "/stores/{store_id}/orders",
    status_code=201,
    # Generated clients accept only the statuses listed here, so the replay's
    # 200 has to be declared or a successful retry looks like a failure.
    responses={
        200: {
            "model": OrderOut,
            "description": "The order this Idempotency-Key already made. Nothing new was placed.",
        }
    },
    dependencies=[Depends(deliver_soon)],
)
async def place_order(
    shop: Annotated[PublicStore, Depends(get_public_store)],
    user: CurrentUser,
    data: OrderCreate,
    session: Session,
    response: Response,
    gateway: Annotated[PaymentGateway | None, Depends(get_payment_gateway)],
    idempotency_key: Annotated[
        str, Header(description="A new random value per order, e.g. a UUID. Reuse it to retry.")
    ],
) -> OrderOut:
    """Places an order at the store's current prices.

    Send the same `Idempotency-Key` again after a timeout or a lost connection:
    the answer is the order that was already made, never a second one. For an
    online order, call `POST /orders/{id}/payment` next.
    """
    if not _KEY.fullmatch(idempotency_key):
        raise AppError(
            422,
            "request.invalid_idempotency_key",
            "The Idempotency-Key is not valid",
            "Use 8 to 64 letters, digits or - . _ :",
        )
    placed = await service.place_order(
        session,
        shop,
        user,
        data,
        idempotency_key=idempotency_key,
        online_payments_available=gateway is not None,
    )
    if not placed.created:
        response.status_code = 200
    return await order_out(session, placed.order)


@router.get("/orders")
async def list_my_orders(
    user: CurrentUser,
    session: Session,
    store_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: UUID | None = None,
) -> Page[OrderSummary]:
    """The signed-in customer's orders, newest first."""
    rows = list(
        await repository.list_own_orders(
            session, user_id=user.id, store_id=store_id, before=cursor, limit=limit
        )
    )
    return Page(
        items=[OrderSummary.model_validate(order) for order in rows[:limit]],
        next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None,
    )


@router.get("/orders/{order_id}")
async def read_my_order(user: CurrentUser, order_id: UUID, session: Session) -> OrderOut:
    order = await repository.get_own_order(session, user_id=user.id, order_id=order_id)
    if order is None:
        raise not_found("order")
    return await order_out(session, order)


@router.post("/orders/{order_id}/cancel", dependencies=[Depends(deliver_soon)])
async def cancel_my_order(user: CurrentUser, order_id: UUID, session: Session) -> OrderOut:
    """Cancels an order the store has not started on. Its stock is freed."""
    return await order_out(session, await service.cancel_own_order(session, user, order_id))
