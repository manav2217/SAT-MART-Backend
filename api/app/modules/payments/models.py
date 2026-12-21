import enum
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin, enum_values
from app.core.ids import uuid7
from app.modules.orders.models import Order


class PaymentRecordStatus(enum.StrEnum):
    CREATED = "created"
    PAID = "paid"
    FAILED = "failed"
    REFUNDED = "refunded"


class Payment(TimestampMixin, Base):
    """One attempt to pay for an order through the payment provider."""

    __tablename__ = "payments"
    __table_args__ = (Index("ix_payments_order_id", "order_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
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


class RefundStatus(enum.StrEnum):
    # Waiting to be sent to the provider.
    QUEUED = "queued"
    # A sender has it. It may or may not have reached the provider, so the next
    # try asks the provider first (see refunds.py).
    SENDING = "sending"
    # The provider accepted it; the money is on its way to the customer.
    STARTED = "started"
    # The provider sent the money back.
    PROCESSED = "processed"
    # Not done, and no longer retried by itself. Staff try again or refund by hand.
    FAILED = "failed"
    # Staff said they refunded another way. Never sent.
    MANUAL = "manual"


class RefundReason(enum.StrEnum):
    # The order was cancelled after it was paid.
    CANCELLED = "cancelled"
    # A second payment for an order that was already paid.
    PAID_TWICE = "paid_twice"


def _enum(cls: type[enum.StrEnum], name: str) -> Enum:
    return Enum(
        cls,
        name=name,
        native_enum=False,
        length=20,
        create_constraint=True,
        values_callable=enum_values,
    )


class Refund(TimestampMixin, Base):
    """Giving back one online payment, through the provider.

    At most one per provider payment (`provider_payment_id` is unique), and
    always the whole payment: so the same money can never be sent back twice.
    """

    __tablename__ = "refunds"
    __table_args__ = (
        Index("ix_refunds_order_id", "order_id"),
        # What a sender has to look at.
        Index(
            "ix_refunds_due",
            "next_attempt_at",
            postgresql_where="status IN ('queued', 'sending', 'started')",
        ),
        CheckConstraint("amount_paise > 0", name="amount_positive"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    order_id: Mapped[UUID] = mapped_column(ForeignKey(Order.id, ondelete="CASCADE"))
    provider_payment_id: Mapped[str] = mapped_column(String(64), unique=True)
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[RefundReason] = mapped_column(_enum(RefundReason, "refund_reason"))
    status: Mapped[RefundStatus] = mapped_column(
        _enum(RefundStatus, "refund_status"), server_default=RefundStatus.QUEUED.value
    )
    provider_refund_id: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(String(300))
