"""Queries for orders.

A customer's own orders are found by user id: the customer is the boundary.
Staff queries (milestone 4) take a store scope instead.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.models import Order, OrderCounter, OrderItem, OrderStatus

FIRST_ORDER_NUMBER = 1001


async def lock_idempotency_key(
    session: AsyncSession, *, user_id: UUID, store_id: UUID, key: str
) -> None:
    """Makes two requests with the same key run one after the other."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:value, 0))"),
        {"value": f"order:{user_id}:{store_id}:{key}"},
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
