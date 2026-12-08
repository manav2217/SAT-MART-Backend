from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, enum_values
from app.core.ids import uuid7
from app.modules.identity.models import User
from app.modules.notifications.models import DeviceApp
from app.modules.tenancy.models import Store


class AppError(Base):
    """An error reported by one of the apps, so problems on people's phones can be seen."""

    __tablename__ = "app_errors"
    __table_args__ = (
        Index("ix_app_errors_created_at", "created_at"),
        Index("ix_app_errors_user_id_created_at", "user_id", "created_at"),
        Index("ix_app_errors_client_hash_created_at", "client_hash", "created_at"),
        Index("ix_app_errors_store_id_created_at", "store_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey(User.id, ondelete="SET NULL"))
    # Which store's app or dashboard it happened in, when known.
    store_id: Mapped[UUID | None] = mapped_column(ForeignKey(Store.id, ondelete="SET NULL"))
    # A one-way fingerprint of the sender's address, used only to limit floods.
    client_hash: Mapped[str] = mapped_column(String(32))
    app: Mapped[DeviceApp] = mapped_column(
        Enum(
            DeviceApp,
            name="app_error_app",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=enum_values,
        )
    )
    platform: Mapped[str | None] = mapped_column(String(40))
    app_version: Mapped[str | None] = mapped_column(String(40))
    location: Mapped[str | None] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(String(2000))
