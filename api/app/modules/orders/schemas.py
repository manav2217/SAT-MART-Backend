import enum
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.orders.models import (
    Actor,
    Fulfillment,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
)

MAX_LINES = 100
MAX_QTY = 1000


class CartLine(BaseModel):
    item_id: UUID
    qty: Annotated[Decimal, Field(gt=0, le=MAX_QTY, decimal_places=3)]


class OrderCreate(BaseModel):
    """What the customer wants. Prices are never sent; the server uses its own."""

    model_config = ConfigDict(str_strip_whitespace=True)

    items: Annotated[list[CartLine], Field(min_length=1, max_length=MAX_LINES)]
    fulfillment: Fulfillment
    payment_method: PaymentMethod
    # Needed for delivery.
    address_id: UUID | None = None
    notes: Annotated[str | None, Field(max_length=500)] = None
    # The total the customer was shown. If prices changed since, the order is
    # refused instead of charging a different amount.
    expected_total_paise: Annotated[int | None, Field(ge=0)] = None


class OrderLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: UUID
    name: str
    unit: str | None
    price_paise: int
    mrp_paise: int
    qty: Decimal
    line_total_paise: int


class OrderSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    store_id: UUID
    order_no: int
    status: OrderStatus
    fulfillment: Fulfillment
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    total_paise: int
    created_at: datetime


class OrderOut(OrderSummary):
    subtotal_paise: int
    delivery_fee_paise: int
    address: dict[str, Any] | None
    customer_name: str | None
    customer_phone: str | None
    notes: str | None
    # Online orders waiting for payment: pay before this time.
    payment_expires_at: datetime | None
    items: list[OrderLineOut]


# --- staff ------------------------------------------------------------------


class StaffOrderSummary(OrderSummary):
    customer_name: str | None
    customer_phone: str | None


class OrderEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    # Equal when the entry is about payment, not a change of status.
    from_status: OrderStatus | None
    to_status: OrderStatus
    actor: Actor
    actor_user_id: UUID | None
    note: str | None
    created_at: datetime


class StaffOrderOut(OrderOut):
    history: list[OrderEventOut]


class StatusChange(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    status: OrderStatus
    # Shown in the order's history, e.g. why it was cancelled.
    note: Annotated[str | None, Field(max_length=300)] = None


class DeliveryAction(enum.StrEnum):
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    CASH_RECEIVED = "cash_received"


class DeliveryActionIn(BaseModel):
    action: DeliveryAction
