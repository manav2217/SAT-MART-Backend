import enum
from uuid import UUID

from sqlalchemy import Enum, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin
from app.core.ids import uuid7
from app.modules.identity.models import User
from app.modules.tenancy.permissions import Role


def _enum_values(enum_class: type[enum.Enum]) -> list[str]:
    return [str(member.value) for member in enum_class]


class Tenant(TimestampMixin, Base):
    """A business on the platform. The boundary that data never crosses."""

    __tablename__ = "tenants"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    is_active: Mapped[bool] = mapped_column(server_default=true())


class Store(TimestampMixin, Base):
    """An outlet of a tenant. Customers shop at a store."""

    __tablename__ = "stores"
    __table_args__ = (
        # Lets other tables reference (id, tenant_id) together, so a row can
        # never point at a store of a different tenant.
        UniqueConstraint("id", "tenant_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id), index=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    timezone: Mapped[str] = mapped_column(String(64), server_default="Asia/Kolkata")
    is_active: Mapped[bool] = mapped_column(server_default=true())


class Membership(TimestampMixin, Base):
    """A user's role in one store. Customers have no membership."""

    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("store_id", "user_id"),
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id), index=True)
    store_id: Mapped[UUID] = mapped_column()
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), index=True)
    role: Mapped[Role] = mapped_column(
        Enum(
            Role,
            name="role",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=_enum_values,
        )
    )
