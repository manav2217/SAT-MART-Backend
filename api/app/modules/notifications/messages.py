"""The words of every order notification, in one place.

Each function answers: for this change of status, what does this audience
need to hear? None means nothing.
"""

from dataclasses import dataclass, field

from app.modules.orders.models import (
    Actor,
    Fulfillment,
    Order,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
)

S = OrderStatus


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    data: dict[str, str] = field(default_factory=dict[str, str])


def rupees(paise: int) -> str:
    """₹1,23,456.5 - Indian digit grouping, no trailing zeros."""
    whole, fraction = divmod(abs(paise), 100)
    digits = str(whole)
    head, tail = digits[:-3], digits[-3:]
    groups = [head[max(i - 2, 0) : i] for i in range(len(head), 0, -2)][::-1]
    text = ",".join([*groups, tail])
    if fraction:
        text += f".{fraction:02d}".rstrip("0")
    return f"{'-' if paise < 0 else ''}₹{text}"


def _data(order: Order, status: OrderStatus) -> dict[str, str]:
    return {"order_id": str(order.id), "status": status.value}


def how_it_is_paid(order: Order) -> str:
    if order.payment_method is PaymentMethod.ONLINE:
        return "Paid online"
    return "Pay at the shop" if order.fulfillment is Fulfillment.PICKUP else "Cash on delivery"


def how_it_is_fulfilled(order: Order) -> str:
    return "Shop pickup" if order.fulfillment is Fulfillment.PICKUP else "Home delivery"


def for_customer(order: Order, status: OrderStatus, shop_name: str) -> Message | None:
    n = f"#{order.order_no}"
    pickup = order.fulfillment is Fulfillment.PICKUP
    paid = order.payment_status in (PaymentStatus.PAID, PaymentStatus.REFUND_PENDING)
    texts: dict[OrderStatus, tuple[str, str]] = {
        S.CONFIRMED: (f"Order {n} confirmed", "We're preparing your order."),
        S.PACKED: (
            f"Order {n} is packed",
            "We'll let you know when it's ready to collect."
            if pickup
            else "It will be out for delivery soon.",
        ),
        S.OUT_FOR_DELIVERY: (f"Order {n} is out for delivery", "It's on the way to you."),
        S.READY_FOR_PICKUP: (
            f"Order {n} is ready for pickup",
            f"Please collect it from {shop_name}.",
        ),
        S.COMPLETED: (
            f"Order {n} picked up" if pickup else f"Order {n} delivered",
            f"Thank you for shopping with {shop_name}!",
        ),
        S.CANCELLED: (
            f"Order {n} was cancelled",
            "Your payment will be refunded. Contact the shop if you have any questions."
            if paid
            else "Contact the shop if you have any questions.",
        ),
    }
    text = texts.get(status)
    return Message(text[0], text[1], _data(order, status)) if text else None


def is_new_order(previous: OrderStatus | None, status: OrderStatus) -> bool:
    """An order becomes news to the shop when it is placed: at once for cash,
    once paid for online."""
    return status is S.PLACED and previous is not S.PLACED


def is_customer_cancellation(
    previous: OrderStatus | None, status: OrderStatus, actor: Actor
) -> bool:
    """The customer cancelled an order the shop had already been told about."""
    return status is S.CANCELLED and previous is S.PLACED and actor is Actor.CUSTOMER


def for_staff(
    order: Order, previous: OrderStatus | None, status: OrderStatus, actor: Actor
) -> Message | None:
    n = f"#{order.order_no}"
    if is_new_order(previous, status):
        parts = [order.customer_name, how_it_is_fulfilled(order), how_it_is_paid(order)]
        return Message(
            f"New order {n} · {rupees(order.total_paise)}",
            " · ".join(part for part in parts if part),
            _data(order, status),
        )
    if is_customer_cancellation(previous, status, actor):
        return Message(
            f"Order {n} cancelled",
            f"{order.customer_name or 'The customer'} cancelled the order.",
            _data(order, status),
        )
    return None


def for_delivery(order: Order, previous: OrderStatus | None, status: OrderStatus) -> Message | None:
    """For delivery staff: a home-delivery order is packed and ready to take out."""
    if order.fulfillment is not Fulfillment.DELIVERY or status is not S.PACKED:
        return None
    if previous is S.PACKED:
        return None
    cash_due = (
        order.payment_method is PaymentMethod.COD and order.payment_status is not PaymentStatus.PAID
    )
    pay = f"Collect {rupees(order.total_paise)} cash" if cash_due else "Already paid"
    return Message(
        f"Order #{order.order_no} ready for delivery",
        " · ".join(part for part in (order.customer_name, pay) if part),
        _data(order, status),
    )


def refund_needed(
    order: Order, *, paid_twice: str | None = None, auto_failed: str | None = None
) -> Message:
    """paid_twice: the provider's id of an extra payment for an order already paid.
    auto_failed: why the automatic refund could not be made."""
    if auto_failed:
        return Message(
            f"Automatic refund failed for order #{order.order_no}",
            f"{auto_failed}. Try the refund again from the order, or refund by hand.",
            _data(order, order.status),
        )
    body = (
        f"{rupees(order.total_paise)} was paid a second time online (payment {paid_twice}). "
        "Refund that payment; the order itself is paid."
        if paid_twice
        else f"{rupees(order.total_paise)} was paid online for an order that is cancelled."
    )
    return Message(f"Refund needed for order #{order.order_no}", body, _data(order, order.status))
