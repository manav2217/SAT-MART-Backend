"""Notification tables: devices to push to, the queue of things to announce,
and the list staff see in the dashboard."""

import enum
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, ForeignKeyConstraint, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, enum_values
from app.core.ids import uuid7
from app.modules.identity.models import User
from app.modules.orders.models import Order
from app.modules.tenancy.models import Store, Tenant


class DeviceApp(enum.StrEnum):
    CUSTOMER = "customer"
    DASHBOARD = "dashboard"


def _enum(enum_class: type[enum.Enum], name: str) -> Enum:
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        length=20,
        create_constraint=True,
        values_callable=enum_values,
    )


class DeviceToken(Base):
    """A phone or browser that wants push notifications.

    A token belongs to whoever is signed in on that device now: phones change
    hands and people sign out and in, so registering moves the token.
    """

    __tablename__ = "device_tokens"
    __table_args__ = (Index("ix_device_tokens_user_id", "user_id"),)

    token: Mapped[str] = mapped_column(String(512), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id, ondelete="CASCADE"))
    app: Mapped[DeviceApp] = mapped_column(_enum(DeviceApp, "device_app"))
    platform: Mapped[str | None] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OutboxEvent(Base):
    """Something that happened and must be announced.

    Written in the same transaction as the change itself, so an announcement
    exists exactly when the change does. A separate step delivers it and
    retries on failure.
    """

    __tablename__ = "outbox_events"
    __table_args__ = (
        # What is waiting to be delivered, oldest first.
        Index("ix_outbox_events_pending", "next_attempt_at", postgresql_where="done_at IS NULL"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Set when delivered, or when given up on (then `last_error` says why).
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))


class StaffNoticeKind(enum.StrEnum):
    NEW_ORDER = "new_order"
    CANCELLED = "cancelled"
    REFUND_NEEDED = "refund_needed"


class StaffNotice(Base):
    """One line of the dashboard's notification list. Shared by the store's staff."""

    __tablename__ = "staff_notices"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        Index("ix_staff_notices_store_id_id", "store_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    kind: Mapped[StaffNoticeKind] = mapped_column(_enum(StaffNoticeKind, "staff_notice_kind"))
    order_id: Mapped[UUID | None] = mapped_column(ForeignKey(Order.id, ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
