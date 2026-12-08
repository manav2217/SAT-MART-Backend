"""Catalogue rules: what staff may create and change."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, not_found
from app.modules.catalogue import repository
from app.modules.catalogue.models import Banner, Category, Item, ItemSource
from app.modules.catalogue.schemas import (
    BannerCreate,
    BannerPatch,
    CategoryCreate,
    CategoryPatch,
    ItemCreate,
    ItemPatch,
)
from app.modules.media.images import check_image_path
from app.modules.tenancy.context import StoreScope

# Fields the billing software owns on a synced item. A change made in the
# dashboard would be overwritten by the next sync, so it is refused instead.
SYNC_OWNED_FIELDS = frozenset(
    {"name", "barcode", "brand", "unit", "mrp_paise", "price_paise", "stock", "gst_rate"}
)


async def _check_category(session: AsyncSession, scope: StoreScope, category_id: object) -> None:
    if category_id is None:
        return
    if not isinstance(category_id, UUID) or (
        await repository.get_category(session, scope, category_id) is None
    ):
        raise AppError(
            422, "category.unknown", "Unknown category", "Pick a category of this store."
        )


def _check_image(scope: StoreScope, path: object) -> None:
    check_image_path(scope, path if isinstance(path, str) else None)


# --- categories -------------------------------------------------------------


async def create_category(
    session: AsyncSession, scope: StoreScope, data: CategoryCreate
) -> Category:
    check_image_path(scope, data.image_path)
    category = Category(tenant_id=scope.tenant_id, store_id=scope.store_id, **data.model_dump())
    session.add(category)
    await session.flush()
    return category


async def update_category(
    session: AsyncSession, scope: StoreScope, category_id: UUID, patch: CategoryPatch
) -> Category:
    category = await repository.get_category(session, scope, category_id)
    if category is None:
        raise not_found("category")
    changes = patch.changes()
    _check_image(scope, changes.get("image_path"))
    for name, value in changes.items():
        setattr(category, name, value)
    await session.flush()
    return category


async def delete_category(session: AsyncSession, scope: StoreScope, category_id: UUID) -> None:
    category = await repository.get_category(session, scope, category_id)
    if category is None:
        raise not_found("category")
    await repository.delete_category(session, scope, category)


# --- items ------------------------------------------------------------------


async def create_item(session: AsyncSession, scope: StoreScope, data: ItemCreate) -> Item:
    await _check_category(session, scope, data.category_id)
    check_image_path(scope, data.image_path)
    values = data.model_dump()
    values["mrp_paise"] = _mrp(values["mrp_paise"], values["price_paise"])
    item = Item(
        tenant_id=scope.tenant_id, store_id=scope.store_id, source=ItemSource.MANUAL, **values
    )
    session.add(item)
    await session.flush()
    return item


async def update_item(
    session: AsyncSession, scope: StoreScope, item_id: UUID, patch: ItemPatch
) -> Item:
    item = await repository.get_item(session, scope, item_id)
    if item is None:
        raise not_found("item")
    changes = patch.changes()

    if item.source is ItemSource.SYNC:
        blocked = sorted(SYNC_OWNED_FIELDS & changes.keys())
        if blocked:
            raise AppError(
                409,
                "item.managed_by_sync",
                "This item comes from the billing software",
                f"Change {', '.join(blocked)} in the billing software. "
                "The next sync brings it here.",
            )
    if "category_id" in changes:
        await _check_category(session, scope, changes["category_id"])
    _check_image(scope, changes.get("image_path"))

    for name, value in changes.items():
        setattr(item, name, value)
    item.mrp_paise = _mrp(item.mrp_paise, item.price_paise)
    await session.flush()
    return item


def _mrp(mrp_paise: int, price_paise: int) -> int:
    """No MRP means the MRP is the selling price, so no false discount is shown."""
    return mrp_paise or price_paise


def in_stock(item: Item) -> bool:
    return item.available > Decimal(0)


# At or below this many left, customers are told the number.
LOW_STOCK_SHOWN_AT = Decimal(10)


def low_stock_qty(item: Item) -> Decimal | None:
    left = item.available
    return left if Decimal(0) < left <= LOW_STOCK_SHOWN_AT else None


# --- banners ----------------------------------------------------------------


async def create_banner(session: AsyncSession, scope: StoreScope, data: BannerCreate) -> Banner:
    await _check_category(session, scope, data.category_id)
    check_image_path(scope, data.image_path)
    banner = Banner(tenant_id=scope.tenant_id, store_id=scope.store_id, **data.model_dump())
    session.add(banner)
    await session.flush()
    return banner


async def update_banner(
    session: AsyncSession, scope: StoreScope, banner_id: UUID, patch: BannerPatch
) -> Banner:
    banner = await repository.get_banner(session, scope, banner_id)
    if banner is None:
        raise not_found("banner")
    changes = patch.changes()
    if "category_id" in changes:
        await _check_category(session, scope, changes["category_id"])
    _check_image(scope, changes.get("image_path"))
    for name, value in changes.items():
        setattr(banner, name, value)
    await session.flush()
    return banner


async def delete_banner(session: AsyncSession, scope: StoreScope, banner_id: UUID) -> None:
    banner = await repository.get_banner(session, scope, banner_id)
    if banner is None:
        raise not_found("banner")
    await session.delete(banner)
    await session.flush()
