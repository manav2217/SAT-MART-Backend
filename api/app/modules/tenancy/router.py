from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import not_found
from app.modules.identity.deps import CurrentUser
from app.modules.tenancy import repository, rules
from app.modules.tenancy.context import (
    PublicStore,
    StoreContext,
    get_public_store,
    require,
)
from app.modules.tenancy.permissions import Permission, Role

router = APIRouter(tags=["tenancy"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]


class MyMembership(BaseModel):
    tenant_id: UUID
    store_id: UUID
    store_name: str
    store_slug: str
    role: Role


class StoreOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    slug: str
    timezone: str


class Member(BaseModel):
    user_id: UUID
    full_name: str | None
    email: str | None
    phone: str | None
    role: Role


@router.get("/me/memberships")
async def list_my_memberships(user: CurrentUser, session: Session) -> list[MyMembership]:
    """The stores the signed-in user works at, with their role in each."""
    rows = await repository.list_memberships_of_user(session, user_id=user.id)
    return [
        MyMembership(
            tenant_id=membership.tenant_id,
            store_id=store.id,
            store_name=store.name,
            store_slug=store.slug,
            role=membership.role,
        )
        for membership, store in rows
    ]


@router.get("/admin/stores/{store_id}")
async def read_store(
    context: Annotated[StoreContext, Depends(require(Permission.STORE_READ))], session: Session
) -> StoreOut:
    store = await repository.get_store(session, context)
    if store is None:
        raise not_found("store")
    return StoreOut.model_validate(store)


@router.get("/admin/stores/{store_id}/members")
async def list_store_members(
    context: Annotated[StoreContext, Depends(require(Permission.MEMBERS_READ))], session: Session
) -> list[Member]:
    rows = await repository.list_members(session, context)
    return [
        Member(
            user_id=user.id,
            full_name=user.full_name,
            email=user.email,
            phone=user.phone,
            role=membership.role,
        )
        for membership, user in rows
    ]


# --- how the store takes orders ---------------------------------------------

Paise = Annotated[int, Field(ge=0, le=9_999_999_999)]
Pincode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]


class StoreRulesOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    phone: str | None
    address: str | None
    is_open: bool
    delivery_enabled: bool
    pickup_enabled: bool
    cod_enabled: bool
    online_payment_enabled: bool
    delivery_fee_paise: int
    free_delivery_above_paise: int | None
    min_order_paise: int
    delivery_pincodes: list[str]
    payment_window_minutes: int


class Storefront(BaseModel):
    """What the customer app needs to show a store and its checkout."""

    id: UUID
    name: str
    slug: str
    rules: StoreRulesOut


class StoreRulesPatch(BaseModel):
    """Only the fields that are sent are changed."""

    phone: Annotated[str | None, Field(max_length=32)] = None
    address: Annotated[str | None, Field(max_length=500)] = None
    is_open: bool | None = None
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


@router.get("/stores/{store_id}")
async def read_storefront(
    shop: Annotated[PublicStore, Depends(get_public_store)], session: Session
) -> Storefront:
    store = await repository.get_active_store(session, store_id=shop.store_id)
    if store is None:
        raise not_found("store")
    return Storefront(
        id=store.id,
        name=store.name,
        slug=store.slug,
        rules=StoreRulesOut.model_validate(await rules.get_rules(session, shop)),
    )


@router.get("/admin/stores/{store_id}/settings")
async def read_store_settings(
    context: Annotated[StoreContext, Depends(require(Permission.STORE_READ))], session: Session
) -> StoreRulesOut:
    return StoreRulesOut.model_validate(await rules.get_rules(session, context))


@router.patch("/admin/stores/{store_id}/settings")
async def update_store_settings(
    context: Annotated[StoreContext, Depends(require(Permission.SETTINGS_MANAGE))],
    patch: StoreRulesPatch,
    session: Session,
) -> StoreRulesOut:
    changes = {name: getattr(patch, name) for name in patch.model_fields_set}
    return StoreRulesOut.model_validate(await rules.update_rules(session, context, changes))
