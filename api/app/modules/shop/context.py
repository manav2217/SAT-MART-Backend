"""The staff context: who is making a staff request, and with what role.

Every staff endpoint depends on `require(permission)`. It is the single place
that turns "this signed-in user" into a verified staff role.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import forbidden
from app.modules.identity.deps import CurrentUser
from app.modules.shop.models import Membership
from app.modules.shop.permissions import Permission, Role, role_allows


@dataclass(frozen=True)
class StaffContext:
    user_id: UUID
    role: Role


async def get_role(session: AsyncSession, user_id: UUID) -> Role | None:
    """The user's staff role, or None for a customer."""
    return await session.scalar(select(Membership.role).where(Membership.user_id == user_id))


async def get_staff_context(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
) -> StaffContext:
    role = await get_role(session, user.id)
    if role is None:
        raise forbidden()
    return StaffContext(user_id=user.id, role=role)


def require(permission: Permission) -> Callable[[StaffContext], Awaitable[StaffContext]]:
    """Dependency: the caller is staff and their role allows `permission`."""

    async def dependency(
        context: Annotated[StaffContext, Depends(get_staff_context)],
    ) -> StaffContext:
        if not role_allows(context.role, permission):
            raise forbidden()
        return context

    return dependency
