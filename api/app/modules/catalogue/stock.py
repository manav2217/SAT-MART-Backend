"""Holding stock for orders.

`items.stock` is what the billing software reports; this module never changes
it. An order that is placed adds its quantities to `items.reserved`, and takes
them off again when it is cancelled or completed (a completed order is billed
in the billing software, which lowers `stock` at the next sync).
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import Item
from app.modules.tenancy.context import StoreScope


async def lock_items(
    session: AsyncSession, scope: StoreScope, item_ids: Sequence[UUID]
) -> dict[UUID, Item]:
    """The store's items with these ids, locked until the transaction ends.

    Rows are locked in id order, so two orders for the same items wait for each
    other instead of deadlocking. Items of another store are simply not found.
    """
    result = await session.scalars(
        select(Item)
        .where(
            Item.tenant_id == scope.tenant_id,
            Item.store_id == scope.store_id,
            Item.id.in_(item_ids),
        )
        .order_by(Item.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {item.id: item for item in result}


async def reserve(session: AsyncSession, quantities: Mapping[UUID, Decimal]) -> None:
    """Call only with rows locked by `lock_items` and checked to have enough available."""
    for item_id, qty in sorted(quantities.items()):
        await session.execute(
            update(Item).where(Item.id == item_id).values(reserved=Item.reserved + qty)
        )


async def release(session: AsyncSession, quantities: Mapping[UUID, Decimal]) -> None:
    for item_id, qty in sorted(quantities.items()):
        await session.execute(
            update(Item)
            .where(Item.id == item_id)
            .values(reserved=func.greatest(Item.reserved - qty, 0))
        )
