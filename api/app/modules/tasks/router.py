"""Jobs a scheduler runs by calling the API (Cloud Run has no background workers).

The caller must send the tasks token. Without one configured, these endpoints
answer 404, as if they did not exist.
"""

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.errors import AppError
from app.modules.orders import service as order_service

router = APIRouter(prefix="/internal/tasks", include_in_schema=False)
_bearer = HTTPBearer(auto_error=False)


def require_scheduler(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    expected = settings.tasks_token
    given = credentials.credentials if credentials else ""
    if expected is None or not hmac.compare_digest(
        given.encode(), expected.get_secret_value().encode()
    ):
        raise AppError(404, "not_found", "Not found")


@router.post("/expire-orders", dependencies=[Depends(require_scheduler)])
async def expire_orders(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, int]:
    """Cancels online orders that were not paid in time. Run every few minutes."""
    return {"expired": await order_service.expire_unpaid_orders(session)}
