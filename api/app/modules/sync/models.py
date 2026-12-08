"""Sync tables: the keys the shop's sync agent signs in with, and its run history."""

import enum
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin, enum_values
from app.core.ids import uuid7
from app.modules.identity.models import User
from app.modules.tenancy.models import Store, Tenant


class AgentKey(TimestampMixin, Base):
    """A key for one store's sync agent. Only a hash of the key is stored."""

    __tablename__ = "agent_keys"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        Index("ix_agent_keys_store_id", "store_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String(100))
    # The public part of the key: finds the row, and is safe to show in lists.
    prefix: Mapped[str] = mapped_column(String(16), unique=True)
    # SHA-256 of the whole key. The key is random, so no slow hash is needed.
    key_hash: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey(User.id))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SyncStatus(enum.StrEnum):
    RUNNING = "running"
    OK = "ok"
    ERROR = "error"


class SyncRun(Base):
    __tablename__ = "sync_runs"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        Index("ix_sync_runs_store_id_started_at", "store_id", "started_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    agent_key_id: Mapped[UUID | None] = mapped_column(ForeignKey(AgentKey.id))
    status: Mapped[SyncStatus] = mapped_column(
        Enum(
            SyncStatus,
            name="sync_status",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=enum_values,
        ),
        server_default=SyncStatus.RUNNING.value,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    items_upserted: Mapped[int] = mapped_column(server_default="0")
    items_created: Mapped[int] = mapped_column(server_default="0")
    items_discontinued: Mapped[int] = mapped_column(server_default="0")
    message: Mapped[str | None] = mapped_column(String(500))
