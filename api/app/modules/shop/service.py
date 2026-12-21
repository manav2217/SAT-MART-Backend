"""Operator actions on the shop, used by the CLI."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity import service as identity_service
from app.modules.identity.tokens import TokenClaims
from app.modules.shop.models import Membership
from app.modules.shop.permissions import Role


async def make_owner(session: AsyncSession, *, auth_subject: str) -> UUID:
    """Gives this login the owner role, creating the user if needed. Returns the user id.

    Someone who is already staff is promoted to owner.
    """
    user = await identity_service.get_or_create_user(
        session, TokenClaims(subject=auth_subject, phone=None, email=None)
    )
    membership = await session.scalar(select(Membership).where(Membership.user_id == user.id))
    if membership is None:
        session.add(Membership(user_id=user.id, role=Role.OWNER))
    else:
        membership.role = Role.OWNER
    await session.flush()
    return user.id
