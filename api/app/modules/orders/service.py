"""Order rules: placing an order, moving it through its statuses, cancelling it.

Prices, stock and totals are always worked out here from the database; nothing
the client sends about money is trusted.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, not_found
from app.modules.addresses.router import get_own_address
from app.modules.catalogue import stock
from app.modules.catalogue.models import Item
from app.modules.identity.models import User
from app.modules.notifications import hooks as notify
from app.modules.orders import repository, state
from app.modules.orders.models import (
    Actor,
    Fulfillment,
    Order,
    OrderEvent,
    OrderItem,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
)
from app.modules.orders.schemas import DeliveryAction, OrderCreate
from app.modules.tenancy import rules as store_rules
from app.modules.tenancy.context import StoreScope

# Stops scripted order spam: this many orders per customer per store in the window.
MAX_RECENT_ORDERS = 5
RECENT_WINDOW = timedelta(minutes=10)
# Cash orders hold stock until staff finish or cancel them, with no time limit,
# so a few accounts could otherwise make the whole shop "out of stock".
MAX_OPEN_CASH_ORDERS = 3
# The most of one item one order may take, in its unit (pieces, kg, litres).
MAX_LINE_QTY = Decimal(50)


def _refuse(code: str, title: str, detail: str | None = None, **extra: object) -> AppError:
    return AppError(409, code, title, detail, extra=extra)


def _qty_text(qty: Decimal) -> str:
    return format(qty.normalize(), "f")


def line_total(price_paise: int, qty: Decimal) -> int:
    """Whole paise, half rounded up (2.5 kg at Rs 33.33 is Rs 83.33, not 83.32)."""
    return int((Decimal(price_paise) * qty).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _request_hash(data: OrderCreate) -> str:
    lines = sorted((str(line.item_id), str(line.qty.normalize())) for line in data.items)
    body = [
        lines,
        data.fulfillment.value,
        data.payment_method.value,
        str(data.address_id),
        data.notes or "",
    ]
    return hashlib.sha256(json.dumps(body).encode()).hexdigest()


@dataclass(frozen=True)
class Placed:
    order: Order
    # False when this request was a retry and the order already existed.
    created: bool


async def place_order(
    session: AsyncSession,
    shop: StoreScope,
    user: User,
    data: OrderCreate,
    *,
    idempotency_key: str,
    online_payments_available: bool,
) -> Placed:
    request_hash = _request_hash(data)
    await repository.lock_customer(session, user_id=user.id, store_id=shop.store_id)
    existing = await repository.find_by_idempotency_key(
        session, user_id=user.id, store_id=shop.store_id, key=idempotency_key
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise _refuse(
                "order.idempotency_key_reused",
                "This request key was already used for a different order",
                "Use a new Idempotency-Key for a new order.",
            )
        return Placed(order=existing, created=False)

    recent = await repository.count_recent(
        session, user_id=user.id, store_id=shop.store_id, since=RECENT_WINDOW
    )
    if recent >= MAX_RECENT_ORDERS:
        raise AppError(
            429,
            "order.too_many",
            "Too many orders in a short time",
            "Please wait a few minutes and try again.",
        )
    if data.payment_method is PaymentMethod.COD and (
        await repository.count_open_cash(session, user_id=user.id, store_id=shop.store_id)
        >= MAX_OPEN_CASH_ORDERS
    ):
        raise _refuse(
            "order.too_many_open",
            "You already have several orders in progress",
            f"Wait for one to be completed or cancel one first (at most "
            f"{MAX_OPEN_CASH_ORDERS} cash orders at a time).",
            max_open=MAX_OPEN_CASH_ORDERS,
        )

    rules = await store_rules.get_rules(session, shop)
    if not rules.is_open:
        raise _refuse("store.closed", "The store is not taking orders right now")
    if data.fulfillment is Fulfillment.DELIVERY and not rules.delivery_enabled:
        raise _refuse("order.delivery_unavailable", "Home delivery is not available right now")
    if data.fulfillment is Fulfillment.PICKUP and not rules.pickup_enabled:
        raise _refuse("order.pickup_unavailable", "Store pickup is not available right now")
    if data.payment_method is PaymentMethod.COD and not rules.cod_enabled:
        raise _refuse("order.cod_unavailable", "Cash on delivery is not available right now")
    if data.payment_method is PaymentMethod.ONLINE and not (
        rules.online_payment_enabled and online_payments_available
    ):
        raise _refuse("order.online_unavailable", "Online payment is not available right now")

    address_snapshot: dict[str, object] | None = None
    if data.fulfillment is Fulfillment.DELIVERY:
        address = (
            await get_own_address(session, user.id, data.address_id) if data.address_id else None
        )
        if address is None:
            raise AppError(422, "order.address_required", "Please choose a delivery address")
        if not rules.delivers_to(address.pincode):
            raise _refuse(
                "order.pincode_not_served",
                f"Sorry, we do not deliver to pincode {address.pincode} yet",
                pincode=address.pincode,
            )
        address_snapshot = {
            name: getattr(address, name)
            for name in (
                "label",
                "recipient_name",
                "phone",
                "line1",
                "line2",
                "landmark",
                "city",
                "state",
                "pincode",
            )
        }

    # The same item on two cart lines is one line of the order.
    wanted: dict[UUID, Decimal] = {}
    for line in data.items:
        wanted[line.item_id] = wanted.get(line.item_id, Decimal(0)) + line.qty

    items = await stock.lock_items(session, shop, list(wanted))
    lines: list[OrderItem] = []
    for item_id, qty in wanted.items():
        item = items.get(item_id)
        _check_line(item, item_id, qty)
        assert item is not None  # noqa: S101 - _check_line raised otherwise
        lines.append(
            OrderItem(
                item_id=item.id,
                name=item.name,
                unit=item.unit,
                price_paise=item.price_paise,
                mrp_paise=item.mrp_paise,
                qty=qty,
                line_total_paise=line_total(item.price_paise, qty),
            )
        )

    subtotal = sum(line.line_total_paise for line in lines)
    if subtotal < rules.min_order_paise:
        raise _refuse(
            "order.below_minimum",
            f"Minimum order amount is ₹{rules.min_order_paise / 100:g}",
            min_order_paise=rules.min_order_paise,
        )
    fee = rules.delivery_fee_for(subtotal) if data.fulfillment is Fulfillment.DELIVERY else 0
    total = subtotal + fee
    if data.expected_total_paise is not None and data.expected_total_paise != total:
        raise _refuse(
            "order.price_changed",
            "Prices have changed since you opened your cart",
            "Review your cart and try again.",
            total_paise=total,
        )

    online = data.payment_method is PaymentMethod.ONLINE
    now = datetime.now(UTC)
    order = Order(
        tenant_id=shop.tenant_id,
        store_id=shop.store_id,
        order_no=await repository.next_order_number(session, shop.store_id),
        user_id=user.id,
        status=OrderStatus.PENDING_PAYMENT if online else OrderStatus.PLACED,
        fulfillment=data.fulfillment,
        payment_method=data.payment_method,
        payment_status=PaymentStatus.PENDING,
        subtotal_paise=subtotal,
        delivery_fee_paise=fee,
        total_paise=total,
        address=address_snapshot,
        customer_name=(address_snapshot or {}).get("recipient_name") or user.full_name,
        customer_phone=(address_snapshot or {}).get("phone") or user.phone,
        notes=data.notes or None,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        payment_expires_at=(
            now + timedelta(minutes=rules.payment_window_minutes) if online else None
        ),
        stock_reserved=True,
    )
    session.add(order)
    await session.flush()
    for line in lines:
        line.order_id = order.id
    session.add_all(lines)
    session.add(
        OrderEvent(
            order_id=order.id,
            from_status=None,
            to_status=order.status,
            actor=Actor.CUSTOMER,
            actor_user_id=user.id,
        )
    )
    await stock.reserve(session, wanted)
    notify.order_status_changed(session, order, None, Actor.CUSTOMER)
    await session.flush()
    await session.refresh(order)
    return Placed(order=order, created=True)


def _check_line(item: Item | None, item_id: UUID, qty: Decimal) -> None:
    if item is None or not item.is_active or item.discontinued or item.price_paise <= 0:
        raise _refuse(
            "order.item_unavailable",
            "An item in your cart is no longer available",
            item_id=str(item_id),
        )
    if qty > MAX_LINE_QTY:
        raise _refuse(
            "order.qty_limit",
            f"At most {_qty_text(MAX_LINE_QTY)} of {item.name} per order",
            item_id=str(item_id),
            max_qty=_qty_text(MAX_LINE_QTY),
        )
    if item.available <= 0:
        raise _refuse("order.out_of_stock", f"{item.name} is out of stock", item_id=str(item_id))
    if qty > item.available:
        raise _refuse(
            "order.insufficient_stock",
            f"Only {_qty_text(item.available)} left of {item.name}",
            item_id=str(item_id),
            available=_qty_text(item.available),
        )


async def transition(
    session: AsyncSession,
    order: Order,
    target: OrderStatus,
    *,
    actor: Actor,
    actor_user_id: UUID | None = None,
    note: str | None = None,
) -> None:
    """Moves a locked order to `target`. The only place an order's status changes."""
    state.check(order.status, target, order.fulfillment)
    previous = order.status
    order.status = target

    if target in state.FINAL and order.stock_reserved:
        await stock.release(session, await repository.quantities(session, order.id))
        order.stock_reserved = False
    if target is OrderStatus.CANCELLED and order.payment_status is PaymentStatus.PAID:
        # The customer has paid for something they will not get.
        order.payment_status = PaymentStatus.REFUND_PENDING
        if order.payment_method is PaymentMethod.ONLINE:
            notify.refund_needed(session, order)

    session.add(
        OrderEvent(
            order_id=order.id,
            from_status=previous,
            to_status=target,
            actor=actor,
            actor_user_id=actor_user_id,
            note=note,
        )
    )
    notify.order_status_changed(session, order, previous, actor)
    await session.flush()


async def cancel_own_order(session: AsyncSession, user: User, order_id: UUID) -> Order:
    """A customer may cancel until the store starts on the order."""
    order = await repository.get_own_order(session, user_id=user.id, order_id=order_id, lock=True)
    if order is None:
        raise not_found("order")
    if order.status is OrderStatus.CANCELLED:
        return order
    if order.status not in (OrderStatus.PENDING_PAYMENT, OrderStatus.PLACED):
        raise _refuse(
            "order.already_in_progress",
            "This order is already being prepared",
            "Please call the store.",
        )
    if order.payment_status is PaymentStatus.PAID:
        raise _refuse(
            "order.already_paid",
            "This order is already paid",
            "Please call the store to cancel and get a refund.",
        )
    await transition(
        session, order, OrderStatus.CANCELLED, actor=Actor.CUSTOMER, actor_user_id=user.id
    )
    return order


async def expire_unpaid_orders(
    session: AsyncSession, *, now: datetime | None = None, limit: int = 200
) -> int:
    """Cancels online orders that were not paid in time and frees their stock."""
    overdue = await repository.lock_overdue_unpaid(
        session, now=now or datetime.now(UTC), limit=limit
    )
    for order in overdue:
        await transition(
            session,
            order,
            OrderStatus.CANCELLED,
            actor=Actor.SYSTEM,
            note="Not paid in time",
        )
    return len(overdue)


# --- staff ------------------------------------------------------------------


def _payment_note(session: AsyncSession, order: Order, user_id: UUID, note: str) -> None:
    """A history entry that is about money, not a change of status."""
    session.add(
        OrderEvent(
            order_id=order.id,
            from_status=order.status,
            to_status=order.status,
            actor=Actor.STAFF,
            actor_user_id=user_id,
            note=note,
        )
    )


async def staff_set_status(
    session: AsyncSession,
    shop: StoreScope,
    order_id: UUID,
    target: OrderStatus,
    *,
    user_id: UUID,
    note: str | None = None,
) -> Order:
    order = await repository.get_store_order(session, shop, order_id, lock=True)
    if order is None:
        raise not_found("order")
    if order.status is target:
        # A second tap, or two people at once: already done.
        return order
    if order.status is OrderStatus.PENDING_PAYMENT and target is not OrderStatus.CANCELLED:
        raise _refuse(
            "order.awaiting_payment",
            "This order has not been paid yet",
            "It moves on by itself when the payment arrives. It can only be cancelled.",
        )
    await transition(session, order, target, actor=Actor.STAFF, actor_user_id=user_id, note=note)
    return order


async def _take_cash(session: AsyncSession, order: Order, user_id: UUID) -> None:
    if order.payment_status is PaymentStatus.PAID:
        return
    if order.payment_method is not PaymentMethod.COD:
        raise _refuse("order.not_cash", "This order is paid online, not in cash")
    if order.status is OrderStatus.CANCELLED or order.payment_status is not PaymentStatus.PENDING:
        raise _refuse("order.no_payment_due", "No payment is due for this order")
    order.payment_status = PaymentStatus.PAID
    _payment_note(session, order, user_id, "Cash received")
    await session.flush()


async def staff_cash_received(
    session: AsyncSession, shop: StoreScope, order_id: UUID, *, user_id: UUID
) -> Order:
    order = await repository.get_store_order(session, shop, order_id, lock=True)
    if order is None:
        raise not_found("order")
    await _take_cash(session, order, user_id)
    return order


async def staff_mark_refunded(
    session: AsyncSession, shop: StoreScope, order_id: UUID, *, user_id: UUID
) -> Order:
    """Records that the money was given back. The refund itself is made by hand."""
    order = await repository.get_store_order(session, shop, order_id, lock=True)
    if order is None:
        raise not_found("order")
    if order.payment_status is PaymentStatus.REFUNDED:
        return order
    if order.payment_status is not PaymentStatus.REFUND_PENDING:
        raise _refuse("order.no_refund_due", "No refund is due for this order")
    order.payment_status = PaymentStatus.REFUNDED
    _payment_note(session, order, user_id, "Refund made")
    await session.flush()
    return order


async def delivery_action(
    session: AsyncSession,
    shop: StoreScope,
    order_id: UUID,
    action: DeliveryAction,
    *,
    user_id: UUID,
) -> Order:
    """The three things a delivery person does. Only for orders on the delivery screen."""
    order = await repository.get_delivery(session, shop, order_id, lock=True)
    if order is None:
        raise not_found("order")
    if action is DeliveryAction.CASH_RECEIVED:
        if order.status is OrderStatus.PACKED:
            raise _refuse("order.not_out_yet", "Take the order out for delivery first")
        await _take_cash(session, order, user_id)
        return order
    target = (
        OrderStatus.OUT_FOR_DELIVERY
        if action is DeliveryAction.OUT_FOR_DELIVERY
        else OrderStatus.COMPLETED
    )
    if order.status is not target:
        await transition(session, order, target, actor=Actor.STAFF, actor_user_id=user_id)
    return order
