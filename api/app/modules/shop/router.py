from datetime import UTC, datetime, time
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.modules.identity.deps import CurrentUser
from app.modules.identity.models import User
from app.modules.shop import rules
from app.modules.shop.context import StaffContext, get_role, require
from app.modules.shop.models import Membership
from app.modules.shop.permissions import Permission, Role

router = APIRouter(tags=["shop"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]


class MyStaffRole(BaseModel):
    role: Role
    shop_name: str


class Member(BaseModel):
    user_id: UUID
    full_name: str | None
    email: str | None
    phone: str | None
    role: Role


@router.get("/me/staff")
async def read_my_staff_role(user: CurrentUser, session: Session) -> MyStaffRole | None:
    """The signed-in user's staff role at the shop, or null for a customer."""
    role = await get_role(session, user.id)
    if role is None:
        return None
    shop = await rules.get_rules(session)
    return MyStaffRole(role=role, shop_name=shop.name)


@router.get("/admin/members")
async def list_members(
    _: Annotated[StaffContext, Depends(require(Permission.MEMBERS_READ))], session: Session
) -> list[Member]:
    rows = await session.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .order_by(Membership.created_at)
    )
    return [
        Member(
            user_id=user.id,
            full_name=user.full_name,
            email=user.email,
            phone=user.phone,
            role=membership.role,
        )
        for membership, user in rows.all()
    ]


# --- the shop and how it takes orders ---------------------------------------

Paise = Annotated[int, Field(ge=0, le=9_999_999_999)]
Pincode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]


class ShopRulesOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    phone: str | None
    address: str | None
    is_open: bool
    opens_at: time
    closes_at: time
    delivery_enabled: bool
    pickup_enabled: bool
    cod_enabled: bool
    online_payment_enabled: bool
    delivery_fee_paise: int
    free_delivery_above_paise: int | None
    min_order_paise: int
    delivery_pincodes: list[str]
    payment_window_minutes: int


class ShopSettingsOut(ShopRulesOut):
    name: str
    timezone: str


class Storefront(BaseModel):
    """What the customer app needs to show the shop and its checkout."""

    name: str
    rules: ShopRulesOut
    # Switched on and within its hours. Orders are taken while it is closed
    # but switched on: they wait for `next_opening_at`.
    open_now: bool
    # When a shop outside its hours opens next. Null while it is open, and
    # while it is switched off (it then takes no orders).
    next_opening_at: datetime | None


class ShopSettingsPatch(BaseModel):
    """Only the fields that are sent are changed."""

    name: Annotated[str | None, Field(min_length=1, max_length=200)] = None
    phone: Annotated[str | None, Field(max_length=32)] = None
    address: Annotated[str | None, Field(max_length=500)] = None
    is_open: bool | None = None
    opens_at: time | None = None
    closes_at: time | None = None
    delivery_enabled: bool | None = None
    pickup_enabled: bool | None = None
    cod_enabled: bool | None = None
    online_payment_enabled: bool | None = None
    delivery_fee_paise: Paise | None = None
    # Null: the delivery fee always applies.
    free_delivery_above_paise: Paise | None = None
    min_order_paise: Paise | None = None
    delivery_pincodes: Annotated[list[Pincode] | None, Field(max_length=500)] = None
    payment_window_minutes: Annotated[int | None, Field(ge=5, le=120)] = None

    @model_validator(mode="after")
    def _no_null_where_a_value_is_needed(self) -> Self:
        nullable = {"phone", "address", "free_delivery_above_paise"}
        for name in self.model_fields_set - nullable:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


@router.get("/shop")
async def read_storefront(session: Session) -> Storefront:
    shop = await rules.get_rules(session)
    now = datetime.now(UTC)
    return Storefront(
        name=shop.name,
        rules=ShopRulesOut.model_validate(shop),
        open_now=shop.open_now(now),
        next_opening_at=shop.next_opening(now),
    )


@router.get("/admin/settings")
async def read_shop_settings(
    _: Annotated[StaffContext, Depends(require(Permission.SHOP_READ))], session: Session
) -> ShopSettingsOut:
    return ShopSettingsOut.model_validate(await rules.get_rules(session))


@router.patch("/admin/settings")
async def update_shop_settings(
    _: Annotated[StaffContext, Depends(require(Permission.SETTINGS_MANAGE))],
    patch: ShopSettingsPatch,
    session: Session,
) -> ShopSettingsOut:
    changes = {name: getattr(patch, name) for name in patch.model_fields_set}
    if "name" in changes:
        changes["name"] = str(changes["name"]).strip()
    for name in ("opens_at", "closes_at"):
        if name in changes:
            # Minutes are enough; seconds would only confuse the dashboard.
            changes[name] = changes[name].replace(second=0, microsecond=0, tzinfo=None)
    if {"opens_at", "closes_at"} & changes.keys():
        current = await rules.get_rules(session)
        if changes.get("opens_at", current.opens_at) == changes.get("closes_at", current.closes_at):
            raise AppError(
                422,
                "shop.hours_empty",
                "Opening and closing times cannot be the same",
                "Choose different times. Closing before opening means open past midnight.",
            )
    return ShopSettingsOut.model_validate(await rules.update_rules(session, changes))
