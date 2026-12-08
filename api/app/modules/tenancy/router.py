from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import not_found
from app.modules.identity.deps import CurrentUser
from app.modules.tenancy import repository
from app.modules.tenancy.context import StoreContext, require
from app.modules.tenancy.permissions import Permission, Role

router = APIRouter(tags=["tenancy"])

Session = Annotated[AsyncSession, Depends(get_session)]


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
