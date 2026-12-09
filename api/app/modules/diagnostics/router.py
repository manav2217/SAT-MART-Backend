"""Error reports from the apps.

Anyone can send one, signed in or not, so it is limited per person and per
network address, and a report over the limit is dropped without complaint: an
app must never show an error because reporting an error failed.
"""

import hashlib
import hmac
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.client import client_address
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.pagination import Page
from app.modules.diagnostics.models import AppError
from app.modules.identity import service as identity_service
from app.modules.identity.deps import get_token_verifier
from app.modules.identity.models import User
from app.modules.identity.tokens import InvalidTokenError, TokenVerifier
from app.modules.notifications.models import DeviceApp
from app.modules.tenancy import repository as tenancy_repository
from app.modules.tenancy.context import StoreContext, require
from app.modules.tenancy.permissions import Permission

router = APIRouter(tags=["diagnostics"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
_bearer = HTTPBearer(auto_error=False)

WINDOW = timedelta(minutes=10)
MAX_PER_USER = 30
MAX_PER_ADDRESS = 60
KEPT_FOR = timedelta(days=30)


class AppErrorIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    app: DeviceApp
    message: Annotated[str, Field(min_length=1, max_length=20_000)]
    platform: Annotated[str | None, Field(max_length=200)] = None
    app_version: Annotated[str | None, Field(max_length=200)] = None
    # The screen or action it happened in.
    location: Annotated[str | None, Field(max_length=1000)] = None
    store_id: UUID | None = None


class AppErrorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    user_id: UUID | None
    app: DeviceApp
    platform: str | None
    app_version: str | None
    location: str | None
    message: str


async def _user_if_signed_in(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
    session: Session,
) -> User | None:
    """A missing or expired login is not an error here."""
    if credentials is None:
        return None
    try:
        claims = await verifier.verify(credentials.credentials)
    except InvalidTokenError:
        return None
    return await identity_service.get_or_create_user(session, claims)


def client_hash(request: Request, settings: Settings) -> str:
    """A fingerprint of the sender's address. The address itself is not kept."""
    address = client_address(request, settings.trusted_proxy_hops)
    # Production always has its own secret (see config); elsewhere a fixed one will do.
    secret = (
        settings.fingerprint_secret.get_secret_value()
        if settings.fingerprint_secret
        else "app-errors"
    )
    return hmac.new(secret.encode(), address.encode(), hashlib.sha256).hexdigest()[:32]


def _cut(text: str | None, length: int) -> str | None:
    return text[:length] if text else None


@router.post("/app-errors", status_code=204)
async def report_app_error(
    report: AppErrorIn,
    request: Request,
    session: Session,
    user: Annotated[User | None, Depends(_user_if_signed_in)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Tells us about an error in one of the apps. Always answers 204."""
    fingerprint = client_hash(request, settings)
    recent = AppError.created_at > func.now() - WINDOW
    if user is not None:
        count = await session.scalar(
            select(func.count()).select_from(AppError).where(AppError.user_id == user.id, recent)
        )
        if (count or 0) >= MAX_PER_USER:
            return
    count = await session.scalar(
        select(func.count())
        .select_from(AppError)
        .where(AppError.client_hash == fingerprint, recent)
    )
    if (count or 0) >= MAX_PER_ADDRESS:
        return

    store_id = report.store_id
    if store_id is not None and (
        await tenancy_repository.get_active_store(session, store_id=store_id) is None
    ):
        store_id = None
    session.add(
        AppError(
            user_id=user.id if user else None,
            store_id=store_id,
            client_hash=fingerprint,
            app=report.app,
            platform=_cut(report.platform, 40),
            app_version=_cut(report.app_version, 40),
            location=_cut(report.location, 200),
            message=report.message[:2000],
        )
    )


@router.get("/admin/stores/{store_id}/app-errors")
async def list_app_errors(
    context: Annotated[StoreContext, Depends(require(Permission.APP_ERRORS_READ))],
    session: Session,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: UUID | None = None,
) -> Page[AppErrorOut]:
    """Errors reported from this store's app and dashboard, newest first."""
    query = select(AppError).where(AppError.store_id == context.store_id)
    if cursor is not None:
        query = query.where(AppError.id < cursor)
    rows = list(await session.scalars(query.order_by(AppError.id.desc()).limit(limit + 1)))
    return Page(
        items=[AppErrorOut.model_validate(row) for row in rows[:limit]],
        next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None,
    )


async def delete_old(session: AsyncSession) -> int:
    result = await session.execute(
        delete(AppError).where(AppError.created_at < func.now() - KEPT_FOR).returning(AppError.id)
    )
    return len(result.all())
