"""Queries for agent keys and sync runs."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.sync.models import AgentKey, SyncRun, SyncStatus


async def get_usable_key_by_prefix(session: AsyncSession, prefix: str) -> AgentKey | None:
    """The key with this prefix, unless it is revoked."""
    return await session.scalar(
        select(AgentKey).where(AgentKey.prefix == prefix, AgentKey.revoked_at.is_(None))
    )


async def list_keys(session: AsyncSession) -> Sequence[AgentKey]:
    result = await session.scalars(
        select(AgentKey).order_by(AgentKey.created_at.desc(), AgentKey.id.desc())
    )
    return result.all()


async def get_key(session: AsyncSession, key_id: UUID) -> AgentKey | None:
    return await session.scalar(select(AgentKey).where(AgentKey.id == key_id))


async def list_runs(session: AsyncSession, *, limit: int) -> Sequence[SyncRun]:
    result = await session.scalars(
        select(SyncRun).order_by(SyncRun.started_at.desc(), SyncRun.id.desc()).limit(limit)
    )
    return result.all()


async def lock_run(session: AsyncSession, run_id: UUID) -> SyncRun | None:
    """The run, locked until the request ends, so batches of one run never interleave."""
    return await session.scalar(select(SyncRun).where(SyncRun.id == run_id).with_for_update())


async def close_running_runs(session: AsyncSession, message: str) -> None:
    await session.execute(
        update(SyncRun)
        .where(SyncRun.status == SyncStatus.RUNNING)
        .values(status=SyncStatus.ERROR, finished_at=func.now(), message=message)
    )
