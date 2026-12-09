"""Devices that want pushes, and the dashboard's notification list."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import forbidden
from app.modules.identity.deps import CurrentUser
from app.modules.notifications.models import DeviceApp, DeviceToken, StaffNotice, StaffNoticeKind
from app.modules.tenancy import repository as tenancy_repository
from app.modules.tenancy.context import StoreContext, require
from app.modules.tenancy.permissions import Permission

router = APIRouter(tags=["notifications"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
MAX_DEVICES_PER_USER = 20

# --- devices ----------------------------------------------------------------


class DeviceIn(BaseModel):
    token: Annotated[str, Field(min_length=20, max_length=512)]
    app: DeviceApp
    platform: Annotated[str | None, Field(max_length=40)] = None


class DeviceOut(BaseModel):
    token: Annotated[str, Field(min_length=20, max_length=512)]


@router.put("/me/devices", status_code=204)
async def register_device(user: CurrentUser, device: DeviceIn, session: Session) -> None:
    """Turns on push notifications for this device. Call again whenever the token changes.

    A token belongs to whoever registered it last: on a shared phone the person
    signed in now gets the notifications, even if the last one never signed out.
    Taking a token over needs the token itself, which only the device (and this
    API) knows, and would only send the taker's own notifications to that phone.
    """
    if device.app is DeviceApp.DASHBOARD and not await tenancy_repository.list_memberships_of_user(
        session, user_id=user.id
    ):
        raise forbidden()
    statement = insert(DeviceToken).values(
        token=device.token, user_id=user.id, app=device.app, platform=device.platform
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[DeviceToken.token],
            set_={
                "user_id": user.id,
                "app": device.app,
                "platform": device.platform,
                "updated_at": func.now(),
            },
        )
    )
    # Keep only a person's most recently used devices.
    stale = (
        select(DeviceToken.token)
        .where(DeviceToken.user_id == user.id)
        .order_by(DeviceToken.updated_at.desc(), DeviceToken.token)
        .offset(MAX_DEVICES_PER_USER)
    )
    await session.execute(delete(DeviceToken).where(DeviceToken.token.in_(stale)))


@router.post("/me/devices/unregister", status_code=204)
async def unregister_device(user: CurrentUser, device: DeviceOut, session: Session) -> None:
    """Turns off push notifications for this device, e.g. on sign-out."""
    await session.execute(
        delete(DeviceToken).where(DeviceToken.token == device.token, DeviceToken.user_id == user.id)
    )


# --- the dashboard's list ---------------------------------------------------


class StaffNoticeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: StaffNoticeKind
    order_id: UUID | None
    title: str
    body: str | None
    created_at: datetime
    read_at: datetime | None


class StaffNoticePage(BaseModel):
    items: list[StaffNoticeOut]
    next_cursor: str | None
    unread: int


class MarkRead(BaseModel):
    # Leave out to mark everything as read.
    ids: Annotated[list[UUID] | None, Field(max_length=200)] = None


Reader = Annotated[StoreContext, Depends(require(Permission.ORDERS_READ))]


def _of_store(context: StoreContext):
    return (StaffNotice.tenant_id == context.tenant_id) & (StaffNotice.store_id == context.store_id)


@router.get("/admin/stores/{store_id}/notifications")
async def list_staff_notices(
    context: Reader,
    session: Session,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: UUID | None = None,
) -> StaffNoticePage:
    """New orders, customer cancellations and refunds to make. Newest first."""
    query = select(StaffNotice).where(_of_store(context))
    if cursor is not None:
        query = query.where(StaffNotice.id < cursor)
    rows = list(await session.scalars(query.order_by(StaffNotice.id.desc()).limit(limit + 1)))
    unread = await session.scalar(
        select(func.count())
        .select_from(StaffNotice)
        .where(_of_store(context), StaffNotice.read_at.is_(None))
    )
    return StaffNoticePage(
        items=[StaffNoticeOut.model_validate(row) for row in rows[:limit]],
        next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None,
        unread=unread or 0,
    )


@router.post("/admin/stores/{store_id}/notifications/read", status_code=204)
async def mark_staff_notices_read(context: Reader, data: MarkRead, session: Session) -> None:
    """Marks notifications as read for the whole store's staff."""
    statement = (
        update(StaffNotice)
        .where(_of_store(context), StaffNotice.read_at.is_(None))
        .values(read_at=datetime.now(UTC))
    )
    if data.ids is not None:
        statement = statement.where(StaffNotice.id.in_(data.ids))
    await session.execute(statement)
