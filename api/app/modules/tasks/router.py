"""Jobs a scheduler runs by calling the API (Cloud Run has no background workers).

Only the scheduler may call them (app/modules/tasks/auth.py); anyone else
gets 404, as if they did not exist.
"""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.modules.diagnostics import router as diagnostics
from app.modules.notifications import delivery
from app.modules.notifications.push import PushSender, get_push_sender
from app.modules.orders import service as order_service
from app.modules.payments import refunds
from app.modules.payments.gateway import PaymentGateway, get_payment_gateway
from app.modules.tasks.auth import require_scheduler

router = APIRouter(prefix="/internal/tasks", include_in_schema=False)


@router.post("/expire-orders", dependencies=[Depends(require_scheduler)])
async def expire_orders(
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
) -> dict[str, int]:
    """Cancels online orders that were not paid in time. Run every few minutes."""
    return {"expired": await order_service.expire_unpaid_orders(session)}


@router.post("/deliver-notifications", dependencies=[Depends(require_scheduler)])
async def deliver_notifications(
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
    sender: Annotated[PushSender | None, Depends(get_push_sender)],
    settings: Annotated[Settings, Depends(get_settings)],
    gateway: Annotated[PaymentGateway | None, Depends(get_payment_gateway)],
) -> dict[str, int]:
    """Sends queued push notifications and refunds, and retries failed ones. Run every minute.

    Refunds ride on this job so that no other scheduler job is needed.
    """
    counts = await delivery.deliver_pending(session, sender, dashboard_url=settings.dashboard_url)
    return counts | await refunds.send_due(session, gateway)


@router.post("/cleanup", dependencies=[Depends(require_scheduler)])
async def cleanup(
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
) -> dict[str, int]:
    """Deletes what is no longer needed. Run once a day."""
    return {
        "app_errors": await diagnostics.delete_old(session),
        "notifications": await delivery.delete_delivered(session, older_than=timedelta(days=7)),
    }
