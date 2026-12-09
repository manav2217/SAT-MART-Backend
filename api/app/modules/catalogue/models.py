"""Catalogue tables: categories, items and banners of one store.

Money is stored in paise (whole numbers). Images are stored as a path inside
the media store, never as a full URL, so the host can change.
"""

import enum
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin, enum_values
from app.core.ids import uuid7
from app.modules.tenancy.models import Store, Tenant


class ItemSource(enum.StrEnum):
    # Created and kept up to date by the shop's billing software, through the sync agent.
    SYNC = "sync"
    # Created by staff in the dashboard.
    MANUAL = "manual"


class Category(TimestampMixin, Base):
    __tablename__ = "categories"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        # Lets items and banners reference (id, store_id) together, so they can
        # never point at a category of a different store.
        UniqueConstraint("id", "store_id"),
        UniqueConstraint("store_id", "external_id"),
        Index("ix_categories_store_id_sort_order", "store_id", "sort_order", "name"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    # The group's name in the billing software. Null for categories made by staff.
    external_id: Mapped[str | None] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(200))
    image_path: Mapped[str | None] = mapped_column(String(300))
    sort_order: Mapped[int] = mapped_column(server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default=true())


class Item(TimestampMixin, Base):
    __tablename__ = "items"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        ForeignKeyConstraint(["category_id", "store_id"], [Category.id, Category.store_id]),
        UniqueConstraint("store_id", "external_id"),
        CheckConstraint("price_paise >= 0", name="price_not_negative"),
        CheckConstraint("mrp_paise >= 0", name="mrp_not_negative"),
        CheckConstraint("reserved >= 0", name="reserved_not_negative"),
        # Listing order, and the cursor used to page through it.
        Index("ix_items_store_id_name_id", "store_id", "name", "id"),
        Index("ix_items_store_id_category_id", "store_id", "category_id"),
        Index("ix_items_store_id_barcode", "store_id", "barcode"),
        # Search by part of the name (ILIKE '%...%'). pg_trgm; see its migration.
        Index(
            "ix_items_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    # The item code in the billing software. Null for items made by staff.
    external_id: Mapped[str | None] = mapped_column(String(100))
    barcode: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    category_id: Mapped[UUID | None] = mapped_column()
    brand: Mapped[str | None] = mapped_column(String(200))
    unit: Mapped[str | None] = mapped_column(String(50))
    mrp_paise: Mapped[int] = mapped_column(BigInteger, server_default="0")
    price_paise: Mapped[int] = mapped_column(BigInteger, server_default="0")
    # Stock as the billing software last reported it.
    stock: Mapped[Decimal] = mapped_column(Numeric(12, 3), server_default="0")
    # Quantity held by orders that are placed but not yet completed or cancelled.
    # What a customer can buy is `stock - reserved`. The sync never touches this.
    reserved: Mapped[Decimal] = mapped_column(Numeric(12, 3), server_default="0")
    gst_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), server_default="0")
    image_path: Mapped[str | None] = mapped_column(String(300))
    # The shop's switch: show or hide in the app.
    is_active: Mapped[bool] = mapped_column(server_default=true())
    is_featured: Mapped[bool] = mapped_column(server_default=false())
    # Set by a sync run when the item is no longer in the billing software.
    discontinued: Mapped[bool] = mapped_column(server_default=false())
    source: Mapped[ItemSource] = mapped_column(
        Enum(
            ItemSource,
            name="item_source",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=enum_values,
        ),
        server_default=ItemSource.MANUAL.value,
    )
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The last sync run that saw this item. No foreign key: run history may be trimmed.
    sync_run_id: Mapped[UUID | None] = mapped_column()

    @property
    def available(self) -> Decimal:
        """How much a customer can still order."""
        return self.stock - self.reserved


class Banner(TimestampMixin, Base):
    __tablename__ = "banners"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        ForeignKeyConstraint(["category_id", "store_id"], [Category.id, Category.store_id]),
        Index("ix_banners_store_id_sort_order", "store_id", "sort_order"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    title: Mapped[str | None] = mapped_column(String(200))
    image_path: Mapped[str] = mapped_column(String(300))
    # Tapping the banner opens this category, if set.
    category_id: Mapped[UUID | None] = mapped_column()
    sort_order: Mapped[int] = mapped_column(server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default=true())
