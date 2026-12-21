"""The numbers on the dashboard's overview page.

"Today" and the days of the week are the shop's own days, in its timezone.
Orders count from the moment the shop hears of them: cancelled orders and
online orders that were never paid are left out.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import and_, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.catalogue.models import Item
from app.modules.orders.models import Order, OrderItem, OrderStatus, PaymentStatus
from app.modules.shop import rules
from app.modules.shop.context import StaffContext, require
from app.modules.shop.permissions import Permission
from app.modules.sync.models import SyncRun, SyncStatus

router = APIRouter(tags=["stats"])

S = OrderStatus
NOT_COUNTED = (S.CANCELLED, S.PENDING_PAYMENT)
IN_PROGRESS = (S.PLACED, S.CONFIRMED, S.PACKED, S.OUT_FOR_DELIVERY, S.READY_FOR_PICKUP)
DAYS = 7
TOP_ITEMS = 5
TOP_ITEMS_DAYS = 30


class DayTotal(BaseModel):
    day: date
    orders: int
    revenue_paise: int


class TopItem(BaseModel):
    item_id: UUID
    name: str
    qty: Decimal
    revenue_paise: int


class Stats(BaseModel):
    today_orders: int
    today_revenue_paise: int
    # Placed and waiting for the shop to confirm.
    new_orders: int
    # Everything not yet completed or cancelled, new ones included.
    open_orders: int
    refunds_pending: int
    total_items: int
    low_stock_items: int
    out_of_stock_items: int
    customers: int
    last_sync_at: datetime | None
    # Oldest first, always `DAYS` entries, today last.
    last_days: list[DayTotal]
    # Best sellers of the last 30 days, by revenue.
    top_items: list[TopItem]


@router.get("/admin/stats")
async def read_stats(
    _: Annotated[StaffContext, Depends(require(Permission.STATS_READ))],
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
    low_stock_at: Annotated[
        Decimal, Query(ge=0, le=1000, description="An item at or below this is low on stock")
    ] = Decimal(5),
) -> Stats:
    zone = literal((await rules.get_rules(session)).timezone)
    local_day = func.date(func.timezone(zone, Order.created_at))
    today = func.date(func.timezone(zone, func.now()))

    counted = Order.status.notin_(NOT_COUNTED)

    orders = (
        await session.execute(
            select(
                func.count().filter(counted, local_day == today),
                func.coalesce(func.sum(Order.total_paise).filter(counted, local_day == today), 0),
                func.count().filter(Order.status == S.PLACED),
                func.count().filter(Order.status.in_(IN_PROGRESS)),
                func.count().filter(Order.payment_status == PaymentStatus.REFUND_PENDING),
                func.count(Order.user_id.distinct()).filter(counted),
            )
        )
    ).one()

    days = (
        await session.execute(
            select(local_day, func.count(), func.coalesce(func.sum(Order.total_paise), 0))
            .where(counted, local_day > today - DAYS)
            .group_by(local_day)
        )
    ).all()
    by_day = {day: (count, revenue) for day, count, revenue in days}
    current: date = (await session.execute(select(today))).scalar_one()

    available = Item.stock - Item.reserved
    on_sale = and_(
        Item.is_active,
        Item.discontinued.is_(False),
    )
    items = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(available > 0, available <= low_stock_at),
                func.count().filter(available <= 0),
            ).where(on_sale)
        )
    ).one()

    top = (
        await session.execute(
            select(
                OrderItem.item_id,
                func.max(OrderItem.name),
                func.sum(OrderItem.qty),
                func.sum(OrderItem.line_total_paise),
            )
            .join(Order, Order.id == OrderItem.order_id)
            .where(counted, local_day > today - TOP_ITEMS_DAYS)
            .group_by(OrderItem.item_id)
            .order_by(func.sum(OrderItem.line_total_paise).desc(), OrderItem.item_id)
            .limit(TOP_ITEMS)
        )
    ).all()

    last_sync = await session.scalar(
        select(func.max(SyncRun.finished_at)).where(SyncRun.status == SyncStatus.OK)
    )

    return Stats(
        today_orders=orders[0],
        today_revenue_paise=orders[1],
        new_orders=orders[2],
        open_orders=orders[3],
        refunds_pending=orders[4],
        customers=orders[5],
        total_items=items[0],
        low_stock_items=items[1],
        out_of_stock_items=items[2],
        last_sync_at=last_sync,
        last_days=[
            DayTotal(
                day=day,
                orders=by_day.get(day, (0, 0))[0],
                revenue_paise=by_day.get(day, (0, 0))[1],
            )
            for day in (
                date.fromordinal(current.toordinal() - back) for back in range(DAYS - 1, -1, -1)
            )
        ],
        top_items=[
            TopItem(item_id=item_id, name=name, qty=qty, revenue_paise=revenue)
            for item_id, name, qty, revenue in top
        ],
    )
