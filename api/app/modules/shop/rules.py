"""The shop's name and ordering rules, with defaults until they are set."""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.shop.models import SHOP_ROW, ShopSettings


@dataclass(frozen=True)
class ShopRules:
    name: str = "SAT MART"
    timezone: str = "Asia/Kolkata"
    phone: str | None = None
    address: str | None = None
    is_open: bool = True
    # Opening hours, the same every day, in the shop's time zone. Closing
    # before opening means the shop is open past midnight.
    opens_at: time = time(10)
    closes_at: time = time(22)
    delivery_enabled: bool = True
    pickup_enabled: bool = True
    cod_enabled: bool = True
    online_payment_enabled: bool = True
    delivery_fee_paise: int = 0
    free_delivery_above_paise: int | None = None
    min_order_paise: int = 0
    delivery_pincodes: list[str] = field(default_factory=list[str])
    payment_window_minutes: int = 15

    def delivery_fee_for(self, subtotal_paise: int) -> int:
        free_above = self.free_delivery_above_paise
        if free_above is not None and subtotal_paise >= free_above:
            return 0
        return self.delivery_fee_paise

    def delivers_to(self, pincode: str) -> bool:
        return not self.delivery_pincodes or pincode in self.delivery_pincodes

    def within_hours(self, now: datetime) -> bool:
        """Whether `now` is inside the opening hours (the open switch aside)."""
        local = now.astimezone(ZoneInfo(self.timezone)).time()
        if self.opens_at < self.closes_at:
            return self.opens_at <= local < self.closes_at
        return local >= self.opens_at or local < self.closes_at

    def open_now(self, now: datetime) -> bool:
        return self.is_open and self.within_hours(now)

    def next_opening(self, now: datetime) -> datetime | None:
        """When the shop next opens, if it is outside its hours at `now`.

        None while it is within its hours, and while it is switched off: then
        nobody knows when it reopens.
        """
        if not self.is_open or self.within_hours(now):
            return None
        zone = ZoneInfo(self.timezone)
        local = now.astimezone(zone)
        opening = datetime.combine(local.date(), self.opens_at, tzinfo=zone)
        if opening <= local:
            opening = datetime.combine(local.date() + timedelta(days=1), self.opens_at, tzinfo=zone)
        return opening


FIELDS = tuple(ShopRules.__dataclass_fields__)


async def get_rules(session: AsyncSession) -> ShopRules:
    row = await session.get(ShopSettings, SHOP_ROW)
    if row is None:
        return ShopRules()
    return ShopRules(**{name: getattr(row, name) for name in FIELDS})


async def update_rules(session: AsyncSession, changes: dict[str, object]) -> ShopRules:
    row = await session.get(ShopSettings, SHOP_ROW)
    if row is None:
        row = ShopSettings(id=SHOP_ROW)
        session.add(row)
    for name, value in changes.items():
        setattr(row, name, value)
    await session.flush()
    await session.refresh(row)
    return ShopRules(**{name: getattr(row, name) for name in FIELDS})
