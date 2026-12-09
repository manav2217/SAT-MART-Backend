"""Sync endpoints.

`/agent/...` is called by a store's sync agent, signed in with an agent key.
`/admin/stores/{store_id}/...` is where staff see run history and manage keys.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import not_found
from app.modules.sync import repository, service
from app.modules.sync.deps import Agent
from app.modules.sync.schemas import (
    AgentIdentity,
    AgentKeyCreate,
    AgentKeyCreated,
    AgentKeyOut,
    CompleteRun,
    FailRun,
    IngestBatch,
    IngestResult,
    SyncRunOut,
)
from app.modules.tenancy import repository as tenancy_repository
from app.modules.tenancy.context import StoreContext, require
from app.modules.tenancy.permissions import Permission

router = APIRouter(tags=["sync"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]

# --- sync agent -------------------------------------------------------------


@router.get("/agent/whoami")
async def agent_whoami(agent: Agent, session: Session) -> AgentIdentity:
    """Which store this key belongs to. The agent calls it to check its setup."""
    store = await tenancy_repository.get_active_store(session, store_id=agent.store_id)
    if store is None:
        raise not_found("store")
    return AgentIdentity(tenant_id=agent.tenant_id, store_id=agent.store_id, store_name=store.name)


@router.post("/agent/sync-runs", status_code=201)
async def start_sync_run(agent: Agent, session: Session) -> SyncRunOut:
    run = await service.start_run(session, agent, key_id=agent.key_id)
    return SyncRunOut.model_validate(run)


@router.post("/agent/sync-runs/{run_id}/items")
async def ingest_items(
    agent: Agent, run_id: UUID, batch: IngestBatch, session: Session
) -> IngestResult:
    """Creates or updates up to 1000 items. Safe to send again after a failure."""
    return await service.ingest_items(session, agent, run_id, batch.items)


@router.post("/agent/sync-runs/{run_id}/complete")
async def complete_sync_run(
    agent: Agent, run_id: UUID, data: CompleteRun, session: Session
) -> SyncRunOut:
    return SyncRunOut.model_validate(await service.complete_run(session, agent, run_id, data))


@router.post("/agent/sync-runs/{run_id}/fail")
async def fail_sync_run(agent: Agent, run_id: UUID, data: FailRun, session: Session) -> SyncRunOut:
    run = await service.fail_run(session, agent, run_id, data.message)
    return SyncRunOut.model_validate(run)


# --- staff ------------------------------------------------------------------


@router.get("/admin/stores/{store_id}/sync-runs")
async def list_sync_runs(
    context: Annotated[StoreContext, Depends(require(Permission.SYNC_READ))],
    session: Session,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[SyncRunOut]:
    """Latest runs first."""
    rows = await repository.list_runs(session, context, limit=limit)
    return [SyncRunOut.model_validate(run) for run in rows]


KeyManager = Annotated[StoreContext, Depends(require(Permission.SYNC_MANAGE))]


@router.get("/admin/stores/{store_id}/agent-keys")
async def list_agent_keys(context: KeyManager, session: Session) -> list[AgentKeyOut]:
    rows = await repository.list_keys(session, context)
    return [AgentKeyOut.model_validate(key) for key in rows]


@router.post("/admin/stores/{store_id}/agent-keys", status_code=201)
async def create_agent_key(
    context: KeyManager, data: AgentKeyCreate, session: Session
) -> AgentKeyCreated:
    """Creates a key for the store's sync agent. The key is shown only in this response."""
    agent_key, key = await service.create_key(
        session, context, name=data.name, created_by=context.user_id
    )
    await session.refresh(agent_key)
    return AgentKeyCreated(**AgentKeyOut.model_validate(agent_key).model_dump(), key=key)


@router.delete("/admin/stores/{store_id}/agent-keys/{key_id}", status_code=204)
async def revoke_agent_key(context: KeyManager, key_id: UUID, session: Session) -> None:
    """Stops the key from working. This cannot be undone; create a new key instead."""
    await service.revoke_key(session, context, key_id)
