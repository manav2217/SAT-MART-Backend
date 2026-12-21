"""The shop's name and ordering rules, with defaults until they are set."""

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.shop.models import SHOP_ROW, ShopSettings


@dataclass(frozen=True)
class ShopRules:
    name: str = "SAT MART"
    timezone: str = "Asia/Kolkata"
    phone: str | None = None
    address: str | None = None
    is_open: bool = True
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
