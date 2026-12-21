"""Order tables.

An order keeps its own copy of everything it was placed with (item names,
prices, the address), so later changes to the catalogue or the customer's
address book never change a past order.
"""

import enum
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin, enum_values
from app.core.ids import uuid7
from app.modules.catalogue.models import Item
from app.modules.identity.models import User


class OrderStatus(enum.StrEnum):
    PENDING_PAYMENT = "pending_payment"
    PLACED = "placed"
    CONFIRMED = "confirmed"
    PACKED = "packed"
    OUT_FOR_DELIVERY = "out_for_delivery"
    READY_FOR_PICKUP = "ready_for_pickup"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class Fulfillment(enum.StrEnum):
    DELIVERY = "delivery"
    PICKUP = "pickup"


class PaymentMethod(enum.StrEnum):
    ONLINE = "online"
    COD = "cod"


class PaymentStatus(enum.StrEnum):
    PENDING = "pending"
    PAID = "paid"
    FAILED = "failed"
    # Money was received for an order that will not be fulfilled.
    REFUND_PENDING = "refund_pending"
    REFUNDED = "refunded"


class Actor(enum.StrEnum):
    CUSTOMER = "customer"
    STAFF = "staff"
    # The payment provider, or a scheduled job.
    SYSTEM = "system"


def _enum(enum_class: type[enum.Enum], name: str) -> Enum:
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        length=20,
        create_constraint=True,
        values_callable=enum_values,
    )


class OrderCounter(Base):
    """The last order number given out. One row, always id 1."""

    __tablename__ = "order_counters"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    last_number: Mapped[int] = mapped_column()


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("order_no"),
        # A retried "place order" request finds the order it already made.
        UniqueConstraint("user_id", "idempotency_key"),
        CheckConstraint("total_paise = subtotal_paise + delivery_fee_paise", name="total_adds_up"),
        Index("ix_orders_user_id_created_at", "user_id", "created_at"),
        Index("ix_orders_status_created_at", "status", "created_at"),
        # Finds unpaid orders whose time to pay has run out.
        Index(
            "ix_orders_payment_expires_at",
            "payment_expires_at",
            postgresql_where="status = 'pending_payment'",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    order_no: Mapped[int] = mapped_column()
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    status: Mapped[OrderStatus] = mapped_column(_enum(OrderStatus, "order_status"))
    fulfillment: Mapped[Fulfillment] = mapped_column(_enum(Fulfillment, "fulfillment"))
    payment_method: Mapped[PaymentMethod] = mapped_column(_enum(PaymentMethod, "payment_method"))
    payment_status: Mapped[PaymentStatus] = mapped_column(
        _enum(PaymentStatus, "payment_status"), server_default=PaymentStatus.PENDING.value
    )
    subtotal_paise: Mapped[int] = mapped_column(BigInteger)
    delivery_fee_paise: Mapped[int] = mapped_column(BigInteger)
    total_paise: Mapped[int] = mapped_column(BigInteger)
    # A copy of the delivery address as it was when the order was placed.
    address: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    customer_name: Mapped[str | None] = mapped_column(String(200))
    customer_phone: Mapped[str | None] = mapped_column(String(32))
    notes: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    # Fingerprint of the request, to tell a retry from a reused key.
    request_hash: Mapped[str] = mapped_column(String(64))
    # Online orders only: pay before this, or the order is cancelled.
    payment_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Placed while the shop was closed: when it opens and starts on the order.
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # True while the order's quantities are counted in `items.reserved`.
    stock_reserved: Mapped[bool] = mapped_column(server_default=false())


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("qty > 0", name="qty_positive"),
        Index("ix_order_items_order_id", "order_id"),
        Index("ix_order_items_item_id", "item_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    order_id: Mapped[UUID] = mapped_column(ForeignKey(Order.id, ondelete="CASCADE"))
    item_id: Mapped[UUID] = mapped_column(ForeignKey(Item.id))
    name: Mapped[str] = mapped_column(String(300))
    unit: Mapped[str | None] = mapped_column(String(50))
    price_paise: Mapped[int] = mapped_column(BigInteger)
    mrp_paise: Mapped[int] = mapped_column(BigInteger)
    qty: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    line_total_paise: Mapped[int] = mapped_column(BigInteger)


class OrderEvent(Base):
    """One line of an order's history: who moved it to which status, and when."""

    __tablename__ = "order_events"
    __table_args__ = (Index("ix_order_events_order_id_created_at", "order_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    order_id: Mapped[UUID] = mapped_column(ForeignKey(Order.id, ondelete="CASCADE"))
    from_status: Mapped[OrderStatus | None] = mapped_column(_enum(OrderStatus, "from_status"))
    to_status: Mapped[OrderStatus] = mapped_column(_enum(OrderStatus, "to_status"))
    actor: Mapped[Actor] = mapped_column(_enum(Actor, "actor"))
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))
    note: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
