"""Queries for tenancy tables.

Functions that read tenant-owned rows for a staff request take a
`StoreContext`; they cannot be called without one.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.models import User
from app.modules.tenancy.models import Membership, Store, Tenant

if TYPE_CHECKING:
    from app.modules.tenancy.context import StoreContext


async def get_active_membership(
    session: AsyncSession, *, store_id: UUID, user_id: UUID
) -> Membership | None:
    """The user's membership of a store, if the store and its tenant are active."""
    return await session.scalar(
        select(Membership)
        .join(Store, Store.id == Membership.store_id)
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .where(
            Membership.store_id == store_id,
            Membership.user_id == user_id,
            Store.is_active,
            Tenant.is_active,
        )
    )


async def get_active_store(session: AsyncSession, *, store_id: UUID) -> Store | None:
    return await session.scalar(
        select(Store)
        .join(Tenant, Tenant.id == Store.tenant_id)
        .where(Store.id == store_id, Store.is_active, Tenant.is_active)
    )


async def list_memberships_of_user(
    session: AsyncSession, *, user_id: UUID
) -> Sequence[Row[Membership, Store]]:
    result = await session.execute(
        select(Membership, Store)
        .join(Store, Store.id == Membership.store_id)
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .where(Membership.user_id == user_id, Store.is_active, Tenant.is_active)
        .order_by(Store.name)
    )
    return result.all()


async def get_store(session: AsyncSession, context: StoreContext) -> Store | None:
    return await session.scalar(
        select(Store).where(Store.id == context.store_id, Store.tenant_id == context.tenant_id)
    )


async def list_members(
    session: AsyncSession, context: StoreContext
) -> Sequence[Row[Membership, User]]:
    result = await session.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == context.tenant_id,
            Membership.store_id == context.store_id,
        )
        .order_by(Membership.created_at)
    )
    return result.all()


async def slug_taken(session: AsyncSession, *, tenant_slug: str, store_slug: str) -> bool:
    tenant = await session.scalar(select(Tenant.id).where(Tenant.slug == tenant_slug))
    store = await session.scalar(select(Store.id).where(Store.slug == store_slug))
    return tenant is not None or store is not None
