"""Queries for orders.

A customer's own orders are found by user id: the customer is the boundary.
Staff queries take a store scope instead.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders import state
from app.modules.orders.models import (
    Fulfillment,
    Order,
    OrderCounter,
    OrderEvent,
    OrderItem,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
)
from app.modules.tenancy.context import StoreScope

FIRST_ORDER_NUMBER = 1001


async def lock_customer(session: AsyncSession, *, user_id: UUID, store_id: UUID) -> None:
    """Makes one customer's orders at one store be placed one after the other.

    Held until the transaction ends. A retry with the same Idempotency-Key then
    finds the first order, and the limits below count every earlier order:
    parallel requests with different keys cannot all slip under them.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:value, 0))"),
        {"value": f"order:{user_id}:{store_id}"},
    )


async def find_by_idempotency_key(
    session: AsyncSession, *, user_id: UUID, store_id: UUID, key: str
) -> Order | None:
    return await session.scalar(
        select(Order).where(
            Order.user_id == user_id, Order.store_id == store_id, Order.idempotency_key == key
        )
    )


async def count_recent(session: AsyncSession, *, user_id: UUID, store_id: UUID, since: timedelta):
    count = await session.scalar(
        select(func.count())
        .select_from(Order)
        .where(
            Order.user_id == user_id,
            Order.store_id == store_id,
            Order.created_at > func.now() - since,
        )
    )
    return count or 0


async def count_open_cash(session: AsyncSession, *, user_id: UUID, store_id: UUID) -> int:
    """Cash orders of this customer at this store that still hold stock."""
    count = await session.scalar(
        select(func.count())
        .select_from(Order)
        .where(
            Order.user_id == user_id,
            Order.store_id == store_id,
            Order.payment_method == PaymentMethod.COD,
            Order.status.in_(state.OPEN),
        )
    )
    return count or 0


async def next_order_number(session: AsyncSession, store_id: UUID) -> int:
    """The store's next order number. Waits for any other order being placed there."""
    statement = insert(OrderCounter).values(store_id=store_id, last_number=FIRST_ORDER_NUMBER)
    statement = statement.on_conflict_do_update(
        index_elements=[OrderCounter.store_id],
        set_={"last_number": OrderCounter.last_number + 1},
    ).returning(OrderCounter.last_number)
    return (await session.execute(statement)).scalar_one()


async def get_own_order(
    session: AsyncSession, *, user_id: UUID, order_id: UUID, lock: bool = False
) -> Order | None:
    query = select(Order).where(Order.user_id == user_id, Order.id == order_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def lock_order(session: AsyncSession, order_id: UUID) -> Order | None:
    """For the payment provider and scheduled jobs, which act on any order."""
    return await session.scalar(
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def list_own_orders(
    session: AsyncSession,
    *,
    user_id: UUID,
    store_id: UUID | None,
    before: UUID | None,
    limit: int,
) -> Sequence[Order]:
    """Newest first. Order ids are time-ordered, so the id is the cursor."""
    query = select(Order).where(Order.user_id == user_id)
    if store_id is not None:
        query = query.where(Order.store_id == store_id)
    if before is not None:
        query = query.where(Order.id < before)
    result = await session.scalars(query.order_by(Order.id.desc()).limit(limit + 1))
    return result.all()


async def list_lines(session: AsyncSession, order_id: UUID) -> Sequence[OrderItem]:
    result = await session.scalars(
        select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.name)
    )
    return result.all()


async def quantities(session: AsyncSession, order_id: UUID) -> dict[UUID, Decimal]:
    result = await session.execute(
        select(OrderItem.item_id, func.sum(OrderItem.qty))
        .where(OrderItem.order_id == order_id)
        .group_by(OrderItem.item_id)
    )
    return {item_id: qty for item_id, qty in result.all()}


async def lock_overdue_unpaid(
    session: AsyncSession, *, now: datetime, limit: int
) -> Sequence[Order]:
    """Unpaid online orders past their time to pay. Skips rows another job holds."""
    result = await session.scalars(
        select(Order)
        .where(Order.status == OrderStatus.PENDING_PAYMENT, Order.payment_expires_at < now)
        .order_by(Order.payment_expires_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return result.all()


# --- staff ------------------------------------------------------------------


def _in_store(scope: StoreScope) -> ColumnElement[bool]:
    return and_(Order.tenant_id == scope.tenant_id, Order.store_id == scope.store_id)


async def get_store_order(
    session: AsyncSession, scope: StoreScope, order_id: UUID, *, lock: bool = False
) -> Order | None:
    query = select(Order).where(_in_store(scope), Order.id == order_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def list_store_orders(
    session: AsyncSession,
    scope: StoreScope,
    *,
    statuses: Sequence[OrderStatus],
    fulfillment: Fulfillment | None,
    payment_status: PaymentStatus | None,
    search: str | None,
    before: UUID | None,
    limit: int,
) -> Sequence[Order]:
    """Newest first. Orders still waiting for payment are listed only when asked for."""
    query = select(Order).where(_in_store(scope))
    if statuses:
        query = query.where(Order.status.in_(statuses))
    else:
        query = query.where(Order.status != OrderStatus.PENDING_PAYMENT)
    if fulfillment is not None:
        query = query.where(Order.fulfillment == fulfillment)
    if payment_status is not None:
        query = query.where(Order.payment_status == payment_status)
    if search:
        digits = "".join(ch for ch in search if ch.isdigit())
        matches = [Order.customer_name.icontains(search, autoescape=True)]
        if digits:
            matches.append(Order.customer_phone.contains(digits, autoescape=True))
            if len(digits) <= 9:
                matches.append(Order.order_no == int(digits))
        query = query.where(or_(*matches))
    if before is not None:
        query = query.where(Order.id < before)
    result = await session.scalars(query.order_by(Order.id.desc()).limit(limit + 1))
    return result.all()


async def list_events(session: AsyncSession, order_id: UUID) -> Sequence[OrderEvent]:
    result = await session.scalars(
        select(OrderEvent).where(OrderEvent.order_id == order_id).order_by(OrderEvent.id)
    )
    return result.all()


# How long a delivered order stays on the delivery screen.
DELIVERED_SHOWN_FOR = timedelta(hours=24)


def on_delivery_screen() -> ColumnElement[bool]:
    """Home-delivery orders that are ready to go out, on their way, or just delivered."""
    return and_(
        Order.fulfillment == Fulfillment.DELIVERY,
        or_(
            Order.status.in_((OrderStatus.PACKED, OrderStatus.OUT_FOR_DELIVERY)),
            and_(
                Order.status == OrderStatus.COMPLETED,
                Order.updated_at > func.now() - DELIVERED_SHOWN_FOR,
            ),
        ),
    )


async def get_delivery(
    session: AsyncSession, scope: StoreScope, order_id: UUID, *, lock: bool = False
) -> Order | None:
    query = select(Order).where(_in_store(scope), on_delivery_screen(), Order.id == order_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def list_deliveries(session: AsyncSession, scope: StoreScope, limit: int) -> Sequence[Order]:
    """Oldest first: the order that has waited longest is at the top."""
    result = await session.scalars(
        select(Order).where(_in_store(scope), on_delivery_screen()).order_by(Order.id).limit(limit)
    )
    return result.all()
