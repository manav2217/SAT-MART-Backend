"""Sync rules: agent keys, and the life of a sync run.

A run is: start, send items in batches, then complete (or fail). Sending the
same batch twice is harmless, so the agent can retry after a network error.
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, not_found
from app.modules.catalogue import ingest
from app.modules.catalogue.ingest import IncomingItem
from app.modules.sync import keys, repository
from app.modules.sync.models import AgentKey, SyncRun, SyncStatus
from app.modules.sync.schemas import CompleteRun, IngestItem, IngestResult
from app.modules.tenancy.context import StoreScope

_OPTIONAL_FIELDS = ("barcode", "brand", "unit", "mrp_paise", "price_paise", "stock", "gst_rate")
MAX_ACTIVE_KEYS = 5

# --- agent keys -------------------------------------------------------------


async def create_key(
    session: AsyncSession, scope: StoreScope, *, name: str, created_by: UUID | None
) -> tuple[AgentKey, str]:
    """Returns the stored row and the key itself, which is not stored."""
    active = [k for k in await repository.list_keys(session, scope) if k.revoked_at is None]
    if len(active) >= MAX_ACTIVE_KEYS:
        raise AppError(
            409,
            "agent_key.too_many",
            "Too many agent keys",
            f"A store can have {MAX_ACTIVE_KEYS} working keys. Revoke one first.",
        )
    new = keys.generate()
    agent_key = AgentKey(
        tenant_id=scope.tenant_id,
        store_id=scope.store_id,
        name=name.strip(),
        prefix=new.prefix,
        key_hash=new.key_hash,
        created_by=created_by,
    )
    session.add(agent_key)
    await session.flush()
    return agent_key, new.key


async def revoke_key(session: AsyncSession, scope: StoreScope, key_id: UUID) -> None:
    agent_key = await repository.get_key(session, scope, key_id)
    if agent_key is None:
        raise not_found("agent_key")
    if agent_key.revoked_at is None:
        agent_key.revoked_at = datetime.now(UTC)
        await session.flush()


# --- sync runs --------------------------------------------------------------


async def start_run(session: AsyncSession, scope: StoreScope, *, key_id: UUID) -> SyncRun:
    # A store has one billing system, so one run at a time. A run still open
    # when the next starts was abandoned (agent crashed or lost its connection).
    await repository.close_running_runs(
        session, scope, "Abandoned: a newer sync started before this one finished."
    )
    run = SyncRun(
        tenant_id=scope.tenant_id,
        store_id=scope.store_id,
        agent_key_id=key_id,
        status=SyncStatus.RUNNING,
    )
    session.add(run)
    await session.flush()
    await session.refresh(run)
    return run


async def _running(session: AsyncSession, scope: StoreScope, run_id: UUID) -> SyncRun:
    run = await repository.lock_run(session, scope, run_id)
    if run is None:
        raise not_found("sync_run")
    if run.status is not SyncStatus.RUNNING:
        raise AppError(
            409, "sync_run.not_running", "This sync run has ended", "Start a new sync run."
        )
    return run


async def ingest_items(
    session: AsyncSession, scope: StoreScope, run_id: UUID, items: list[IngestItem]
) -> IngestResult:
    run = await _running(session, scope, run_id)
    incoming = [
        IncomingItem(
            external_id=item.external_id,
            name=item.name,
            fields={
                name: getattr(item, name)
                for name in _OPTIONAL_FIELDS
                if name in item.model_fields_set
            },
            has_category="category" in item.model_fields_set,
            category=item.category or None,
        )
        for item in items
    ]
    await ingest.refuse_mass_repricing(session, scope, incoming)
    result = await ingest.upsert_items(session, scope, run.id, incoming)
    run.items_upserted += result.upserted
    run.items_created += result.created
    await session.flush()
    return IngestResult(upserted=result.upserted, created=result.created)


async def complete_run(
    session: AsyncSession, scope: StoreScope, run_id: UUID, data: CompleteRun
) -> SyncRun:
    run = await _running(session, scope, run_id)
    # An empty run usually means the source could not be read. Hiding the whole
    # catalogue because of that would empty the shop, so nothing is hidden.
    message = data.message
    if data.discontinue_missing and run.items_upserted > 0:
        missing = await ingest.discontinue_missing(session, scope, run.id)
        run.items_discontinued = missing.hidden
        if missing.held_back:
            note = (
                f"{missing.held_back} items were not in this run and were left on sale: "
                "too many to be real. Check that the shop computer reads the whole stock list."
            )
            message = f"{note} {message}" if message else note
    run.status = SyncStatus.OK
    run.finished_at = datetime.now(UTC)
    run.message = message[:500] if message else None
    await session.flush()
    return run


async def fail_run(session: AsyncSession, scope: StoreScope, run_id: UUID, message: str) -> SyncRun:
    run = await _running(session, scope, run_id)
    run.status = SyncStatus.ERROR
    run.finished_at = datetime.now(UTC)
    run.message = message[:500]
    await session.flush()
    return run
