from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.identity.deps import CurrentUser

router = APIRouter(tags=["identity"])


class Me(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    phone: str | None
    email: str | None
    full_name: str | None


class MePatch(BaseModel):
    """Phone and email belong to the login and are changed there, not here."""

    model_config = ConfigDict(str_strip_whitespace=True)

    full_name: Annotated[str | None, Field(min_length=1, max_length=200)]


@router.get("/me")
async def read_me(user: CurrentUser) -> Me:
    """The signed-in user."""
    return Me.model_validate(user)


@router.patch("/me")
async def update_me(
    user: CurrentUser,
    patch: MePatch,
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
) -> Me:
    user.full_name = patch.full_name
    await session.flush()
    return Me.model_validate(user)
