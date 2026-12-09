"""Queries for catalogue tables. Every function takes the store scope it acts in."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import Banner, Category, Item, ItemSource
from app.modules.tenancy.context import StoreScope


def _in_store[T: (Category, Item, Banner)](
    model: type[T], scope: StoreScope
) -> ColumnElement[bool]:
    return and_(model.tenant_id == scope.tenant_id, model.store_id == scope.store_id)


# --- categories -------------------------------------------------------------


async def list_categories(
    session: AsyncSession, scope: StoreScope, *, only_active: bool
) -> Sequence[Category]:
    query = select(Category).where(_in_store(Category, scope))
    if only_active:
        query = query.where(Category.is_active)
    result = await session.scalars(query.order_by(Category.sort_order, Category.name, Category.id))
    return result.all()


async def get_category(
    session: AsyncSession, scope: StoreScope, category_id: UUID
) -> Category | None:
    return await session.scalar(
        select(Category).where(_in_store(Category, scope), Category.id == category_id)
    )


async def delete_category(session: AsyncSession, scope: StoreScope, category: Category) -> None:
    """Items and banners of the category stay; they just lose their category."""
    await session.execute(
        update(Item)
        .where(_in_store(Item, scope), Item.category_id == category.id)
        .values(category_id=None)
    )
    await session.execute(
        update(Banner)
        .where(_in_store(Banner, scope), Banner.category_id == category.id)
        .values(category_id=None)
    )
    await session.execute(
        delete(Category).where(_in_store(Category, scope), Category.id == category.id)
    )


# --- items ------------------------------------------------------------------


@dataclass(frozen=True)
class ItemFilter:
    category_id: UUID | None = None
    search: str | None = None
    featured: bool | None = None
    # Customers only ever see items that are switched on and still sold.
    only_visible: bool = False
    is_active: bool | None = None
    discontinued: bool | None = None
    source: ItemSource | None = None
    ids: Sequence[UUID] | None = None


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ItemSort(StrEnum):
    NAME = "name"
    PRICE_LOW = "price_asc"
    PRICE_HIGH = "price_desc"


# A cursor is the sort key of the last row of a page: (name, id) when sorting
# by name, (price, name, id) when sorting by price.
type After = tuple[str, UUID] | tuple[int, str, UUID]


def on_sale() -> ColumnElement[bool]:
    """What shoppers may see and buy. An item without a price (a sync that sent
    none, or a manual item not priced yet) is never offered for free."""
    return and_(Item.is_active.is_(True), ~Item.discontinued, Item.price_paise > 0)


def _matching(scope: StoreScope, filters: ItemFilter) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [_in_store(Item, scope)]
    if filters.only_visible:
        conditions.append(on_sale())
    if filters.is_active is not None:
        conditions.append(Item.is_active == filters.is_active)
    if filters.discontinued is not None:
        conditions.append(Item.discontinued == filters.discontinued)
    if filters.source is not None:
        conditions.append(Item.source == filters.source)
    if filters.category_id is not None:
        conditions.append(Item.category_id == filters.category_id)
    if filters.featured is not None:
        conditions.append(Item.is_featured == filters.featured)
    if filters.ids is not None:
        conditions.append(Item.id.in_(filters.ids))
    if filters.search:
        pattern = f"%{_escape_like(filters.search)}%"
        conditions.append(
            or_(Item.name.ilike(pattern, escape="\\"), Item.barcode == filters.search)
        )
    return conditions


async def list_items(
    session: AsyncSession,
    scope: StoreScope,
    filters: ItemFilter,
    *,
    after: After | None,
    limit: int,
    sort: ItemSort = ItemSort.NAME,
) -> Sequence[Item]:
    """Items in `sort` order. Returns up to `limit + 1` rows; the extra row means "more"."""
    query = select(Item).where(*_matching(scope, filters))
    by_name = (Item.name, Item.id)
    if sort is ItemSort.NAME:
        if after is not None:
            query = query.where(tuple_(*by_name) > after)
        query = query.order_by(*by_name)
    elif sort is ItemSort.PRICE_LOW:
        if after is not None:
            query = query.where(tuple_(Item.price_paise, *by_name) > after)
        query = query.order_by(Item.price_paise, *by_name)
    else:
        # Dearest first, but equal prices still by name, so a row comparison
        # in one direction does not fit.
        if after is not None:
            price, *rest = after
            query = query.where(
                or_(
                    Item.price_paise < price,
                    and_(Item.price_paise == price, tuple_(*by_name) > tuple(rest)),
                )
            )
        query = query.order_by(Item.price_paise.desc(), *by_name)
    result = await session.scalars(query.limit(limit + 1))
    return result.all()


async def count_items(session: AsyncSession, scope: StoreScope, filters: ItemFilter) -> int:
    count = await session.scalar(
        select(func.count()).select_from(Item).where(*_matching(scope, filters))
    )
    return count or 0


async def get_item(
    session: AsyncSession, scope: StoreScope, item_id: UUID, *, only_visible: bool = False
) -> Item | None:
    query = select(Item).where(_in_store(Item, scope), Item.id == item_id)
    if only_visible:
        query = query.where(on_sale())
    return await session.scalar(query)


# --- banners ----------------------------------------------------------------


async def list_banners(
    session: AsyncSession, scope: StoreScope, *, only_active: bool
) -> Sequence[Banner]:
    query = select(Banner).where(_in_store(Banner, scope))
    if only_active:
        query = query.where(Banner.is_active)
    result = await session.scalars(query.order_by(Banner.sort_order, Banner.id))
    return result.all()


async def get_banner(session: AsyncSession, scope: StoreScope, banner_id: UUID) -> Banner | None:
    return await session.scalar(
        select(Banner).where(_in_store(Banner, scope), Banner.id == banner_id)
    )
