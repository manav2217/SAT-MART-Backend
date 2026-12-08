from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.modules.identity.models import User
from app.modules.identity.tokens import TokenClaims


async def get_or_create_user(session: AsyncSession, claims: TokenClaims) -> User:
    """The user for a verified token, created on their first request.

    Phone and email are owned by the identity provider, so they are copied
    from the token whenever they change.
    """
    user = await session.scalar(select(User).where(User.auth_subject == claims.subject))

    if user is None:
        # Two first requests can arrive together; the unique constraint decides.
        await session.execute(
            insert(User)
            .values(id=uuid7(), auth_subject=claims.subject, phone=claims.phone, email=claims.email)
            .on_conflict_do_nothing(index_elements=[User.auth_subject])
        )
        user = await session.scalar(select(User).where(User.auth_subject == claims.subject))
        if user is None:  # pragma: no cover - the row exists after the insert above
            raise RuntimeError("user row missing after insert")
        return user

    if user.phone != claims.phone or user.email != claims.email:
        user.phone = claims.phone
        user.email = claims.email
        await session.flush()
    return user
