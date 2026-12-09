"""Dependency that answers "which store's sync agent is calling?"."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.logging import tenant_id_var
from app.modules.sync import keys, repository

_bearer = HTTPBearer(
    auto_error=False, scheme_name="AgentKey", description="A sync agent key (sm_agent_...)"
)

# `last_used_at` is for the dashboard; one write a minute is precise enough.
_LAST_USED_RESOLUTION = timedelta(minutes=1)


@dataclass(frozen=True)
class AgentContext:
    tenant_id: UUID
    store_id: UUID
    key_id: UUID


def _invalid_key() -> AppError:
    # One answer for every failure, so a caller learns nothing about which part was wrong.
    return AppError(
        401,
        "auth.invalid_agent_key",
        "The agent key is not valid",
        "Create a new key in the dashboard and put it in the agent's config.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_agent_context(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
) -> AgentContext:
    if credentials is None:
        raise _invalid_key()
    prefix = keys.prefix_of(credentials.credentials)
    if prefix is None:
        raise _invalid_key()
    agent_key = await repository.get_usable_key_by_prefix(session, prefix)
    if agent_key is None or not keys.matches(credentials.credentials, agent_key.key_hash):
        raise _invalid_key()

    now = datetime.now(UTC)
    if agent_key.last_used_at is None or now - agent_key.last_used_at > _LAST_USED_RESOLUTION:
        agent_key.last_used_at = now

    tenant_id_var.set(str(agent_key.tenant_id))
    return AgentContext(
        tenant_id=agent_key.tenant_id, store_id=agent_key.store_id, key_id=agent_key.id
    )


Agent = Annotated[AgentContext, Depends(get_agent_context)]
