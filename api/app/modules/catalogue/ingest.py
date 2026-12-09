"""Writing items that come from a store's billing software.

Called by the sync module. The rules, taken from the sync that runs today:

- Only fields the billing software owns are written, so photos, descriptions,
  featured flags and visibility set in the dashboard are kept.
- A field no row in the batch carries is left as it is in the database.
- A category is created the first time its name is seen and never renamed.
  An item gets its category only when it is new, so staff can move it later.
- An item that comes back is no longer discontinued.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, and_, func, literal_column, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.ids import uuid7
from app.modules.catalogue.models import Category, Item, ItemSource
from app.modules.tenancy.context import StoreScope

# Optional fields of an incoming row, and what is stored when a row has none.
_OPTIONAL_DEFAULTS: dict[str, Any] = {
    "barcode": None,
    "brand": None,
    "unit": None,
    "mrp_paise": 0,
    "price_paise": 0,
    "stock": Decimal(0),
    "gst_rate": Decimal(0),
}


@dataclass(frozen=True)
class IncomingItem:
    external_id: str
    name: str
    # Only the optional fields the agent actually sent, e.g. {"price_paise": 2700}.
    fields: dict[str, Any]
    # Present (possibly None) only when the agent sends categories at all.
    has_category: bool = False
    category: str | None = None


@dataclass(frozen=True)
class UpsertResult:
    upserted: int
    created: int


async def upsert_items(
    session: AsyncSession, scope: StoreScope, run_id: UUID, incoming: list[IncomingItem]
) -> UpsertResult:
    # The last row wins when a code repeats; one statement cannot touch a row twice.
    by_code = {item.external_id: item for item in incoming}
    items = list(by_code.values())
    if not items:
        return UpsertResult(upserted=0, created=0)

    present = {name for item in items for name in item.fields} & _OPTIONAL_DEFAULTS.keys()
    with_category = any(item.has_category for item in items)
    category_ids = (
        await _ensure_categories(session, scope, {i.category for i in items if i.category})
        if with_category
        else {}
    )

    rows: list[dict[str, Any]] = []
    for item in items:
        row: dict[str, Any] = {
            "id": uuid7(),
            "tenant_id": scope.tenant_id,
            "store_id": scope.store_id,
            "external_id": item.external_id,
            "name": item.name,
            "source": ItemSource.SYNC,
            "discontinued": False,
            "synced_at": func.now(),
            "sync_run_id": run_id,
        }
        for name in present:
            value = item.fields.get(name)
            row[name] = _OPTIONAL_DEFAULTS[name] if value is None else value
        if "mrp_paise" in present and "price_paise" in present and not row["mrp_paise"]:
            row["mrp_paise"] = row["price_paise"]
        if with_category:
            row["category_id"] = category_ids.get(item.category) if item.category else None
        rows.append(row)

    statement = insert(Item).values(rows)
    updated_columns = ["name", "source", "discontinued", "synced_at", "sync_run_id", *present]
    statement = statement.on_conflict_do_update(
        index_elements=[Item.store_id, Item.external_id],
        set_={
            **{name: statement.excluded[name] for name in updated_columns},
            "updated_at": func.now(),
        },
    ).returning(literal_column("(xmax = 0)", Boolean).label("inserted"))
    inserted = (await session.execute(statement)).scalars().all()
    return UpsertResult(upserted=len(rows), created=sum(1 for flag in inserted if flag))


# A batch that moves the price of more than MAX_REPRICED_SHARE of its known,
# priced items (and more than MIN_REPRICED of them) by more than MAX_PRICE_JUMP
# either way is refused: most likely a wrong column mapping, a bug, or someone
# using a leaked agent key. Real price changes (GST, a supplier's rise) are far
# smaller or touch fewer items, and go through.
MAX_PRICE_JUMP = Decimal("0.5")
MAX_REPRICED_SHARE = 0.5
MIN_REPRICED = 25


async def refuse_mass_repricing(
    session: AsyncSession, scope: StoreScope, incoming: list[IncomingItem]
) -> None:
    new_prices = {
        item.external_id: item.fields["price_paise"]
        for item in incoming
        if item.fields.get("price_paise") is not None
    }
    if len(new_prices) <= MIN_REPRICED:
        return
    rows = await session.execute(
        select(Item.external_id, Item.price_paise).where(
            Item.store_id == scope.store_id,
            Item.source == ItemSource.SYNC,
            Item.external_id.in_(list(new_prices)),
            Item.price_paise > 0,
        )
    )
    known = {code: price for code, price in rows if code is not None}
    jumped = [
        code
        for code, old in known.items()
        if abs(Decimal(new_prices[code]) - old) > old * MAX_PRICE_JUMP
    ]
    if len(jumped) > MIN_REPRICED and len(jumped) > len(known) * MAX_REPRICED_SHARE:
        raise AppError(
            409,
            "sync.mass_repricing",
            "Refused: this batch changes most prices by more than half",
            f"{len(jumped)} of {len(known)} items would change price by over "
            f"{int(MAX_PRICE_JUMP * 100)}%. Check the price column mapping in the agent's "
            "config.json; if the prices are right, change them in the dashboard first.",
            extra={"repriced": len(jumped), "known": len(known)},
        )


@dataclass(frozen=True)
class Missing:
    hidden: int
    # Set when nothing was hidden because too much was missing.
    held_back: int = 0


# A run that misses more than this share of the synced items on display (and
# more than MIN_HELD_BACK of them) most likely read only part of the source.
MAX_MISSING_SHARE = 0.5
MIN_HELD_BACK = 25


async def discontinue_missing(session: AsyncSession, scope: StoreScope, run_id: UUID) -> Missing:
    """Hides synced items the run did not see. Never deletes: orders refer to them.

    Hides nothing when the run missed most of the catalogue: a half-read export
    must not empty the shop. The next full run hides what is really gone.
    """
    synced_on_display = and_(
        Item.tenant_id == scope.tenant_id,
        Item.store_id == scope.store_id,
        Item.source == ItemSource.SYNC,
        ~Item.discontinued,
    )
    not_seen = Item.sync_run_id.is_distinct_from(run_id)
    total, missing = (
        await session.execute(
            select(func.count(), func.count().filter(not_seen)).where(synced_on_display)
        )
    ).one()
    if missing > MIN_HELD_BACK and missing > total * MAX_MISSING_SHARE:
        return Missing(hidden=0, held_back=missing)
    result = await session.execute(
        update(Item).where(synced_on_display, not_seen).values(discontinued=True).returning(Item.id)
    )
    return Missing(hidden=len(result.all()))


async def _ensure_categories(
    session: AsyncSession, scope: StoreScope, names: set[str]
) -> dict[str, UUID]:
    if not names:
        return {}
    await session.execute(
        insert(Category)
        .values(
            [
                {
                    "id": uuid7(),
                    "tenant_id": scope.tenant_id,
                    "store_id": scope.store_id,
                    "external_id": name,
                    "name": name,
                }
                for name in sorted(names)
            ]
        )
        .on_conflict_do_nothing(index_elements=[Category.store_id, Category.external_id])
    )
    result = await session.execute(
        select(Category.external_id, Category.id).where(
            Category.tenant_id == scope.tenant_id,
            Category.store_id == scope.store_id,
            Category.external_id.in_(names),
        )
    )
    return {external_id: category_id for external_id, category_id in result.all() if external_id}
