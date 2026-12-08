"""A store's ordering rules, with defaults for a store that has not set any."""

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tenancy.context import StoreScope
from app.modules.tenancy.models import StoreSettings


@dataclass(frozen=True)
class StoreRules:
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


FIELDS = tuple(StoreRules.__dataclass_fields__)


async def get_rules(session: AsyncSession, scope: StoreScope) -> StoreRules:
    row = await session.get(StoreSettings, scope.store_id)
    if row is None or row.tenant_id != scope.tenant_id:
        return StoreRules()
    return StoreRules(**{name: getattr(row, name) for name in FIELDS})


async def update_rules(
    session: AsyncSession, scope: StoreScope, changes: dict[str, object]
) -> StoreRules:
    row = await session.get(StoreSettings, scope.store_id)
    if row is None:
        row = StoreSettings(store_id=scope.store_id, tenant_id=scope.tenant_id)
        session.add(row)
    for name, value in changes.items():
        setattr(row, name, value)
    await session.flush()
    await session.refresh(row)
    return StoreRules(**{name: getattr(row, name) for name in FIELDS})
