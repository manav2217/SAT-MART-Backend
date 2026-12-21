"""Shortcuts for setting up the shop, staff and agent keys in tests."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import Item
from app.modules.identity import service as identity_service
from app.modules.identity.tokens import TokenClaims
from app.modules.shop import service as shop_service
from app.modules.shop.models import Membership
from app.modules.shop.permissions import Role
from app.modules.sync import service as sync_service


@dataclass(frozen=True)
class Shop:
    owner: str
    admin: str = "/v1/admin"
    public: str = "/v1/shop"


async def make_shop(session: AsyncSession, slug: str = "sat-mart") -> Shop:
    """The shop, with `owner-of-<slug>` as its owner."""
    owner = f"owner-of-{slug}"
    await shop_service.make_owner(session, auth_subject=owner)
    return Shop(owner=owner)


async def add_member(session: AsyncSession, shop: Shop, subject: str, role: Role) -> None:
    user = await identity_service.get_or_create_user(
        session, TokenClaims(subject=subject, phone=None, email=None)
    )
    session.add(Membership(user_id=user.id, role=role))
    await session.flush()


async def make_agent_key(session: AsyncSession, shop: Shop) -> str:
    _, key = await sync_service.create_key(session, name="Shop PC", created_by=None)
    return key


def as_agent(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def add_item(session: AsyncSession, shop: Shop, name: str, **values: Any) -> Item:
    """An item on sale: Rs 10, 5 in stock, unless told otherwise."""
    item = Item(name=name, **({"price_paise": 1000, "mrp_paise": 1000, "stock": 5} | values))
    session.add(item)
    await session.flush()
    return item
