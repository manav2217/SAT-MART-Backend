"""Sends queued pushes right after a request, instead of waiting for the scheduler.

Best effort only: the scheduled job (`/internal/tasks/deliver-notifications`)
is what guarantees delivery. This just makes the usual case fast.
"""

import asyncio
import logging
from collections.abc import AsyncIterator

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.modules.notifications.delivery import deliver_pending
from app.modules.notifications.push import PushSender, get_push_sender

logger = logging.getLogger(__name__)
# Keeps running sends from being garbage-collected.
running: set[asyncio.Task[None]] = set()


async def deliver_now(sender: PushSender) -> None:
    try:
        async with get_sessionmaker()() as session:
            await deliver_pending(session, sender, dashboard_url=get_settings().dashboard_url)
            await session.commit()
    except Exception:
        logger.exception("could not send queued notifications; the scheduler will retry")


async def deliver_soon() -> AsyncIterator[None]:
    """Route dependency, in the route's `dependencies=[...]`. It is request-scoped
    and the session is function-scoped, so this runs after the commit (and after
    the response); it does not run at all when the request failed."""
    yield
    sender = get_push_sender()
    if sender is None:
        return
    task = asyncio.create_task(deliver_now(sender))
    running.add(task)
    task.add_done_callback(running.discard)
