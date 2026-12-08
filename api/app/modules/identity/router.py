from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from app.modules.identity.deps import CurrentUser

router = APIRouter(tags=["identity"])


class Me(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    phone: str | None
    email: str | None
    full_name: str | None


@router.get("/me")
async def read_me(user: CurrentUser) -> Me:
    """The signed-in user."""
    return Me.model_validate(user)
