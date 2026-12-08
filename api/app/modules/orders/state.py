"""The order state machine: which status may follow which.

    pending_payment ─► placed ─► confirmed ─► packed ─┬─► out_for_delivery ─┐
                                                      └─► ready_for_pickup ─┴─► completed

Any status before `completed` may also go to `cancelled`. `completed` and
`cancelled` are final.
"""

from app.core.errors import AppError
from app.modules.orders.models import Fulfillment, OrderStatus

S = OrderStatus

_NEXT: dict[OrderStatus, frozenset[OrderStatus]] = {
    S.PENDING_PAYMENT: frozenset({S.PLACED, S.CANCELLED}),
    S.PLACED: frozenset({S.CONFIRMED, S.CANCELLED}),
    S.CONFIRMED: frozenset({S.PACKED, S.CANCELLED}),
    S.PACKED: frozenset({S.OUT_FOR_DELIVERY, S.READY_FOR_PICKUP, S.CANCELLED}),
    S.OUT_FOR_DELIVERY: frozenset({S.COMPLETED, S.CANCELLED}),
    S.READY_FOR_PICKUP: frozenset({S.COMPLETED, S.CANCELLED}),
    S.COMPLETED: frozenset(),
    S.CANCELLED: frozenset(),
}

# A step that only makes sense for one way of getting the order to the customer.
_ONLY_FOR: dict[OrderStatus, Fulfillment] = {
    S.OUT_FOR_DELIVERY: Fulfillment.DELIVERY,
    S.READY_FOR_PICKUP: Fulfillment.PICKUP,
}

FINAL = frozenset({S.COMPLETED, S.CANCELLED})
# Statuses in which the order's quantities are held in stock.
OPEN = frozenset(_NEXT) - FINAL


def allowed(current: OrderStatus, target: OrderStatus, fulfillment: Fulfillment) -> bool:
    if target not in _NEXT[current]:
        return False
    return _ONLY_FOR.get(target, fulfillment) is fulfillment


def check(current: OrderStatus, target: OrderStatus, fulfillment: Fulfillment) -> None:
    if not allowed(current, target, fulfillment):
        raise AppError(
            409,
            "order.invalid_transition",
            "The order cannot move to that status",
            f"An order that is {current.value} cannot become {target.value}.",
        )
