"""Queries for agent keys and sync runs."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.sync.models import AgentKey, SyncRun, SyncStatus
from app.modules.tenancy.context import StoreScope
from app.modules.tenancy.models import Store, Tenant


async def get_usable_key_by_prefix(session: AsyncSession, prefix: str) -> AgentKey | None:
    """The key with this prefix, unless it is revoked or its store or tenant is switched off.

    This is the one lookup that runs before the caller's store is known: the
    key itself is what tells us the store.
    """
    return await session.scalar(
        select(AgentKey)
        .join(Store, Store.id == AgentKey.store_id)
        .join(Tenant, Tenant.id == AgentKey.tenant_id)
        .where(
            AgentKey.prefix == prefix,
            AgentKey.revoked_at.is_(None),
            Store.is_active,
            Tenant.is_active,
        )
    )


async def list_keys(session: AsyncSession, scope: StoreScope) -> Sequence[AgentKey]:
    result = await session.scalars(
        select(AgentKey)
        .where(AgentKey.tenant_id == scope.tenant_id, AgentKey.store_id == scope.store_id)
        .order_by(AgentKey.created_at.desc(), AgentKey.id.desc())
    )
    return result.all()


async def get_key(session: AsyncSession, scope: StoreScope, key_id: UUID) -> AgentKey | None:
    return await session.scalar(
        select(AgentKey).where(
            AgentKey.tenant_id == scope.tenant_id,
            AgentKey.store_id == scope.store_id,
            AgentKey.id == key_id,
        )
    )


async def list_runs(session: AsyncSession, scope: StoreScope, *, limit: int) -> Sequence[SyncRun]:
    result = await session.scalars(
        select(SyncRun)
        .where(SyncRun.tenant_id == scope.tenant_id, SyncRun.store_id == scope.store_id)
        .order_by(SyncRun.started_at.desc(), SyncRun.id.desc())
        .limit(limit)
    )
    return result.all()


async def lock_run(session: AsyncSession, scope: StoreScope, run_id: UUID) -> SyncRun | None:
    """The run, locked until the request ends, so batches of one run never interleave."""
    return await session.scalar(
        select(SyncRun)
        .where(
            SyncRun.tenant_id == scope.tenant_id,
            SyncRun.store_id == scope.store_id,
            SyncRun.id == run_id,
        )
        .with_for_update()
    )


async def close_running_runs(session: AsyncSession, scope: StoreScope, message: str) -> None:
    await session.execute(
        update(SyncRun)
        .where(
            SyncRun.tenant_id == scope.tenant_id,
            SyncRun.store_id == scope.store_id,
            SyncRun.status == SyncStatus.RUNNING,
        )
        .values(status=SyncStatus.ERROR, finished_at=func.now(), message=message)
    )
