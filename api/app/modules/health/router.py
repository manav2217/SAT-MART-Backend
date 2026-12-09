"""Health endpoints for the hosting platform. Not part of the versioned API."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


class Health(BaseModel):
    status: str
    version: str


@router.get("/healthz")
async def healthz() -> Health:
    """The process is up. Does not touch the database."""
    return Health(status="ok", version=get_settings().app_version)


@router.get("/readyz")
async def readyz(
    response: Response, session: Annotated[AsyncSession, Depends(get_session, scope="function")]
) -> Health:
    """The process can reach the database."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("readiness check failed")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return Health(status="database unavailable", version=get_settings().app_version)
    return Health(status="ok", version=get_settings().app_version)
