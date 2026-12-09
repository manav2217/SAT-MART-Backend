"""Catalogue endpoints.

`/stores/{store_id}/...` is what the customer app reads; no login is needed to
browse. `/admin/stores/{store_id}/...` is for staff and needs a role.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import not_found
from app.core.pagination import Page, decode_cursor, encode_cursor, invalid_cursor
from app.modules.catalogue import repository, service
from app.modules.catalogue.models import Banner, Category, Item, ItemSource
from app.modules.catalogue.repository import After, ItemFilter, ItemSort
from app.modules.catalogue.schemas import (
    AdminBanner,
    AdminCategory,
    AdminItem,
    BannerCreate,
    BannerOut,
    BannerPatch,
    CategoryCreate,
    CategoryOut,
    CategoryPatch,
    ItemCount,
    ItemCreate,
    ItemOut,
    ItemPatch,
)
from app.modules.media.storage import MediaStorage, get_media_storage
from app.modules.tenancy.context import PublicStore, StoreContext, get_public_store, require
from app.modules.tenancy.permissions import Permission

router = APIRouter(tags=["catalogue"])

# What shoppers browse is the same for everyone, so caches in front of the API
# (a CDN, the browser) may keep it this long. Stock and prices then show up to
# that much late; placing an order always checks them afresh.
PUBLIC_MAX_AGE = 30


def cache_briefly(response: Response) -> None:
    response.headers["Cache-Control"] = f"public, max-age={PUBLIC_MAX_AGE}"


Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
Media = Annotated[MediaStorage, Depends(get_media_storage)]
Shop = Annotated[PublicStore, Depends(get_public_store)]
Reader = Annotated[StoreContext, Depends(require(Permission.CATALOGUE_READ))]
Manager = Annotated[StoreContext, Depends(require(Permission.CATALOGUE_MANAGE))]

Limit = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str | None, Query(min_length=1, max_length=100)]
Ids = Annotated[list[UUID] | None, Query(max_length=100)]


def _url(media: MediaStorage, path: str | None) -> str | None:
    return media.public_url(path) if path else None


def _category_out(category: Category, media: MediaStorage) -> CategoryOut:
    return CategoryOut(
        id=category.id,
        name=category.name,
        image_url=_url(media, category.image_path),
        sort_order=category.sort_order,
    )


def _item_out(item: Item, media: MediaStorage) -> ItemOut:
    return ItemOut(
        id=item.id,
        name=item.name,
        description=item.description,
        category_id=item.category_id,
        brand=item.brand,
        unit=item.unit,
        barcode=item.barcode,
        mrp_paise=item.mrp_paise,
        price_paise=item.price_paise,
        in_stock=service.in_stock(item),
        low_stock_qty=service.low_stock_qty(item),
        is_featured=item.is_featured,
        image_url=_url(media, item.image_path),
    )


def _admin_category(category: Category, media: MediaStorage) -> AdminCategory:
    return AdminCategory(
        id=category.id,
        external_id=category.external_id,
        name=category.name,
        image_path=category.image_path,
        image_url=_url(media, category.image_path),
        sort_order=category.sort_order,
        is_active=category.is_active,
    )


def _admin_item(item: Item, media: MediaStorage) -> AdminItem:
    return AdminItem(
        id=item.id,
        external_id=item.external_id,
        source=item.source,
        name=item.name,
        description=item.description,
        category_id=item.category_id,
        brand=item.brand,
        unit=item.unit,
        barcode=item.barcode,
        mrp_paise=item.mrp_paise,
        price_paise=item.price_paise,
        stock=item.stock,
        gst_rate=item.gst_rate,
        image_path=item.image_path,
        image_url=_url(media, item.image_path),
        is_active=item.is_active,
        is_featured=item.is_featured,
        discontinued=item.discontinued,
    )


def _admin_banner(banner: Banner, media: MediaStorage) -> AdminBanner:
    return AdminBanner(
        id=banner.id,
        title=banner.title,
        image_path=banner.image_path,
        image_url=media.public_url(banner.image_path),
        category_id=banner.category_id,
        sort_order=banner.sort_order,
        is_active=banner.is_active,
    )


def _after(cursor: str | None, sort: ItemSort = ItemSort.NAME) -> After | None:
    """A cursor made under one sort order is refused under another."""
    if cursor is None:
        return None
    by_price = sort is not ItemSort.NAME
    *price, name, item_id = decode_cursor(cursor, 3 if by_price else 2)
    if not isinstance(name, str) or not isinstance(item_id, str):
        raise invalid_cursor()
    try:
        uuid = UUID(item_id)
    except ValueError as exc:
        raise invalid_cursor() from exc
    if not by_price:
        return name, uuid
    if type(price[0]) is not int:
        raise invalid_cursor()
    return price[0], name, uuid


def _next_cursor(rows: list[Item], limit: int, sort: ItemSort = ItemSort.NAME) -> str | None:
    if len(rows) <= limit:
        return None
    last = rows[limit - 1]
    key = [last.name, str(last.id)]
    return encode_cursor(key if sort is ItemSort.NAME else [last.price_paise, *key])


# --- customer app -----------------------------------------------------------


@router.get("/stores/{store_id}/categories", dependencies=[Depends(cache_briefly)])
async def list_categories(shop: Shop, session: Session, media: Media) -> list[CategoryOut]:
    rows = await repository.list_categories(session, shop, only_active=True)
    return [_category_out(category, media) for category in rows]


@router.get("/stores/{store_id}/items", dependencies=[Depends(cache_briefly)])
async def list_items(
    shop: Shop,
    session: Session,
    media: Media,
    category_id: UUID | None = None,
    q: Search = None,
    featured: bool | None = None,
    ids: Ids = None,
    sort: ItemSort = ItemSort.NAME,
    limit: Limit = 50,
    cursor: str | None = None,
) -> Page[ItemOut]:
    """Items on sale. `q` matches part of the name, or a whole barcode.

    `ids` asks for particular items (a saved cart, a past order); ones no longer
    on sale are simply left out. Keep `sort` the same from page to page.
    """
    filters = ItemFilter(
        category_id=category_id, search=q, featured=featured, ids=ids, only_visible=True
    )
    rows = list(
        await repository.list_items(
            session, shop, filters, after=_after(cursor, sort), limit=limit, sort=sort
        )
    )
    return Page(
        items=[_item_out(item, media) for item in rows[:limit]],
        next_cursor=_next_cursor(rows, limit, sort),
    )


# Declared before /items/{item_id}, which would otherwise take "count" for an id.
@router.get("/stores/{store_id}/items/count", dependencies=[Depends(cache_briefly)])
async def count_items(
    shop: Shop,
    session: Session,
    category_id: UUID | None = None,
    q: Search = None,
    featured: bool | None = None,
) -> ItemCount:
    """How many items on sale match, for "128 items" above a list."""
    filters = ItemFilter(category_id=category_id, search=q, featured=featured, only_visible=True)
    return ItemCount(count=await repository.count_items(session, shop, filters))


@router.get("/stores/{store_id}/items/{item_id}", dependencies=[Depends(cache_briefly)])
async def read_item(shop: Shop, item_id: UUID, session: Session, media: Media) -> ItemOut:
    item = await repository.get_item(session, shop, item_id, only_visible=True)
    if item is None:
        raise not_found("item")
    return _item_out(item, media)


@router.get("/stores/{store_id}/banners", dependencies=[Depends(cache_briefly)])
async def list_banners(shop: Shop, session: Session, media: Media) -> list[BannerOut]:
    rows = await repository.list_banners(session, shop, only_active=True)
    return [
        BannerOut(
            id=banner.id,
            title=banner.title,
            image_url=media.public_url(banner.image_path),
            category_id=banner.category_id,
        )
        for banner in rows
    ]


# --- staff: categories ------------------------------------------------------


@router.get("/admin/stores/{store_id}/categories")
async def admin_list_categories(
    context: Reader, session: Session, media: Media
) -> list[AdminCategory]:
    rows = await repository.list_categories(session, context, only_active=False)
    return [_admin_category(category, media) for category in rows]


@router.post("/admin/stores/{store_id}/categories", status_code=201)
async def admin_create_category(
    context: Manager, data: CategoryCreate, session: Session, media: Media
) -> AdminCategory:
    return _admin_category(await service.create_category(session, context, data), media)


@router.patch("/admin/stores/{store_id}/categories/{category_id}")
async def admin_update_category(
    context: Manager, category_id: UUID, patch: CategoryPatch, session: Session, media: Media
) -> AdminCategory:
    category = await service.update_category(session, context, category_id, patch)
    return _admin_category(category, media)


@router.delete("/admin/stores/{store_id}/categories/{category_id}", status_code=204)
async def admin_delete_category(context: Manager, category_id: UUID, session: Session) -> None:
    """Deletes the category. Its items stay, without a category."""
    await service.delete_category(session, context, category_id)


# --- staff: items -----------------------------------------------------------


@router.get("/admin/stores/{store_id}/items")
async def admin_list_items(
    context: Reader,
    session: Session,
    media: Media,
    category_id: UUID | None = None,
    q: Search = None,
    featured: bool | None = None,
    is_active: bool | None = None,
    discontinued: bool | None = None,
    source: ItemSource | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
) -> Page[AdminItem]:
    filters = ItemFilter(
        category_id=category_id,
        search=q,
        featured=featured,
        is_active=is_active,
        discontinued=discontinued,
        source=source,
    )
    rows = list(
        await repository.list_items(session, context, filters, after=_after(cursor), limit=limit)
    )
    return Page(
        items=[_admin_item(item, media) for item in rows[:limit]],
        next_cursor=_next_cursor(rows, limit),
    )


@router.get("/admin/stores/{store_id}/items/{item_id}")
async def admin_read_item(
    context: Reader, item_id: UUID, session: Session, media: Media
) -> AdminItem:
    item = await repository.get_item(session, context, item_id)
    if item is None:
        raise not_found("item")
    return _admin_item(item, media)


@router.post("/admin/stores/{store_id}/items", status_code=201)
async def admin_create_item(
    context: Manager, data: ItemCreate, session: Session, media: Media
) -> AdminItem:
    """Adds an item by hand. Items from the billing software arrive through the sync agent."""
    return _admin_item(await service.create_item(session, context, data), media)


@router.patch("/admin/stores/{store_id}/items/{item_id}")
async def admin_update_item(
    context: Manager, item_id: UUID, patch: ItemPatch, session: Session, media: Media
) -> AdminItem:
    return _admin_item(await service.update_item(session, context, item_id, patch), media)


# --- staff: banners ---------------------------------------------------------


@router.get("/admin/stores/{store_id}/banners")
async def admin_list_banners(context: Reader, session: Session, media: Media) -> list[AdminBanner]:
    rows = await repository.list_banners(session, context, only_active=False)
    return [_admin_banner(banner, media) for banner in rows]


@router.post("/admin/stores/{store_id}/banners", status_code=201)
async def admin_create_banner(
    context: Manager, data: BannerCreate, session: Session, media: Media
) -> AdminBanner:
    return _admin_banner(await service.create_banner(session, context, data), media)


@router.patch("/admin/stores/{store_id}/banners/{banner_id}")
async def admin_update_banner(
    context: Manager, banner_id: UUID, patch: BannerPatch, session: Session, media: Media
) -> AdminBanner:
    return _admin_banner(await service.update_banner(session, context, banner_id, patch), media)


@router.delete("/admin/stores/{store_id}/banners/{banner_id}", status_code=204)
async def admin_delete_banner(context: Manager, banner_id: UUID, session: Session) -> None:
    await service.delete_banner(session, context, banner_id)
