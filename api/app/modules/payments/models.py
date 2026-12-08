import enum
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, Enum, ForeignKey, ForeignKeyConstraint, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin, enum_values
from app.core.ids import uuid7
from app.modules.orders.models import Order
from app.modules.tenancy.models import Store, Tenant


class PaymentRecordStatus(enum.StrEnum):
    CREATED = "created"
    PAID = "paid"
    FAILED = "failed"
    REFUNDED = "refunded"


class Payment(TimestampMixin, Base):
    """One attempt to pay for an order through the payment provider."""

    __tablename__ = "payments"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        Index("ix_payments_order_id", "order_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    order_id: Mapped[UUID] = mapped_column(ForeignKey(Order.id, ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(20), server_default="razorpay")
    # The provider's id for this attempt. This is how its callbacks find our row.
    provider_order_id: Mapped[str] = mapped_column(String(64), unique=True)
    provider_payment_id: Mapped[str | None] = mapped_column(String(64))
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[PaymentRecordStatus] = mapped_column(
        Enum(
            PaymentRecordStatus,
            name="payment_record_status",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=enum_values,
        ),
        server_default=PaymentRecordStatus.CREATED.value,
    )
    # The provider's last message about this attempt, kept for support.
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
