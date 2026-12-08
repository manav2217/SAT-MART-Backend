"""Shortcuts for setting up tenants, staff and agent keys in tests."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import Item
from app.modules.identity import service as identity_service
from app.modules.identity.tokens import TokenClaims
from app.modules.sync import service as sync_service
from app.modules.tenancy import service as tenancy_service
from app.modules.tenancy.models import Membership, Store
from app.modules.tenancy.permissions import Role


@dataclass(frozen=True)
class Shop:
    tenant_id: UUID
    store_id: UUID
    owner: str

    @property
    def admin(self) -> str:
        return f"/v1/admin/stores/{self.store_id}"

    @property
    def public(self) -> str:
        return f"/v1/stores/{self.store_id}"


async def make_shop(session: AsyncSession, slug: str) -> Shop:
    owner = f"owner-of-{slug}"
    created = await tenancy_service.create_tenant_with_owner(
        session, name=slug.title(), slug=slug, owner_auth_subject=owner
    )
    return Shop(tenant_id=created.tenant_id, store_id=created.store_id, owner=owner)


async def add_member(session: AsyncSession, shop: Shop, subject: str, role: Role) -> None:
    user = await identity_service.get_or_create_user(
        session, TokenClaims(subject=subject, phone=None, email=None)
    )
    session.add(
        Membership(tenant_id=shop.tenant_id, store_id=shop.store_id, user_id=user.id, role=role)
    )
    await session.flush()


async def make_agent_key(session: AsyncSession, shop: Shop) -> str:
    _, key = await sync_service.create_key(session, shop, name="Shop PC", created_by=None)
    return key


def as_agent(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def add_store(session: AsyncSession, shop: Shop, slug: str) -> Shop:
    """A second outlet of the same business, with the same owner."""
    store = Store(tenant_id=shop.tenant_id, name=slug.title(), slug=slug)
    session.add(store)
    await session.flush()
    owner = await identity_service.get_or_create_user(
        session, TokenClaims(subject=shop.owner, phone=None, email=None)
    )
    session.add(
        Membership(tenant_id=shop.tenant_id, store_id=store.id, user_id=owner.id, role=Role.OWNER)
    )
    await session.flush()
    return Shop(tenant_id=shop.tenant_id, store_id=store.id, owner=shop.owner)


async def add_item(session: AsyncSession, shop: Shop, name: str, **values: Any) -> Item:
    """An item on sale: Rs 10, 5 in stock, unless told otherwise."""
    item = Item(
        tenant_id=shop.tenant_id,
        store_id=shop.store_id,
        name=name,
        **({"price_paise": 1000, "mrp_paise": 1000, "stock": 5} | values),
    )
    session.add(item)
    await session.flush()
    return item
