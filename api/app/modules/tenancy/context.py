"""The tenant context: which store a staff request acts on, and with what role.

Every staff endpoint depends on `require(permission)`. It is the single place
that turns "this user, this store id from the URL" into a verified context,
and every tenant-scoped query takes that context as an argument.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import forbidden, not_found
from app.core.logging import tenant_id_var
from app.modules.identity.deps import CurrentUser
from app.modules.tenancy import repository
from app.modules.tenancy.permissions import Permission, Role, role_allows


class StoreScope(Protocol):
    """Anything that pins a query to one store of one tenant.

    Queries on store-owned tables take a scope as an argument, so they cannot
    be written without one. A scope is only ever built by a dependency that
    has checked the caller: staff (`StoreContext`), a sync agent
    (`AgentContext`), or a public request for an active store (`PublicStore`).
    """

    @property
    def tenant_id(self) -> UUID: ...

    @property
    def store_id(self) -> UUID: ...


@dataclass(frozen=True)
class PublicStore:
    """An active store, for endpoints customers use without a staff role."""

    tenant_id: UUID
    store_id: UUID


async def get_public_store(
    store_id: UUID, session: Annotated[AsyncSession, Depends(get_session, scope="function")]
) -> PublicStore:
    store = await repository.get_active_store(session, store_id=store_id)
    if store is None:
        raise not_found("store")
    tenant_id_var.set(str(store.tenant_id))
    return PublicStore(tenant_id=store.tenant_id, store_id=store.id)


@dataclass(frozen=True)
class StoreContext:
    tenant_id: UUID
    store_id: UUID
    user_id: UUID
    role: Role


async def get_store_context(
    store_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
) -> StoreContext:
    membership = await repository.get_active_membership(session, store_id=store_id, user_id=user.id)
    if membership is None:
        # Same answer whether the store does not exist or belongs to someone
        # else, so store ids cannot be probed.
        raise not_found("store")

    tenant_id_var.set(str(membership.tenant_id))
    return StoreContext(
        tenant_id=membership.tenant_id,
        store_id=membership.store_id,
        user_id=user.id,
        role=membership.role,
    )


def require(permission: Permission) -> Callable[[StoreContext], Awaitable[StoreContext]]:
    """Dependency: the caller is a member of the store and their role allows `permission`."""

    async def dependency(
        context: Annotated[StoreContext, Depends(get_store_context)],
    ) -> StoreContext:
        if not role_allows(context.role, permission):
            raise forbidden()
        return context

    return dependency
