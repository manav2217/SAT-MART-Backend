from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin, enum_values
from app.core.ids import uuid7
from app.modules.identity.models import User
from app.modules.tenancy.permissions import Role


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
            values_callable=enum_values,
        )
    )


class StoreSettings(TimestampMixin, Base):
    """How one store takes orders. A store without a row uses the defaults."""

    __tablename__ = "store_settings"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        CheckConstraint("delivery_fee_paise >= 0", name="delivery_fee_not_negative"),
        CheckConstraint("min_order_paise >= 0", name="min_order_not_negative"),
        CheckConstraint("payment_window_minutes BETWEEN 5 AND 120", name="payment_window_in_range"),
    )

    store_id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    phone: Mapped[str | None] = mapped_column(String(32))
    address: Mapped[str | None] = mapped_column(String(500))
    is_open: Mapped[bool] = mapped_column(server_default=true())
    delivery_enabled: Mapped[bool] = mapped_column(server_default=true())
    pickup_enabled: Mapped[bool] = mapped_column(server_default=true())
    cod_enabled: Mapped[bool] = mapped_column(server_default=true())
    online_payment_enabled: Mapped[bool] = mapped_column(server_default=true())
    delivery_fee_paise: Mapped[int] = mapped_column(BigInteger, server_default="0")
    # Orders of at least this much are delivered free. Null: the fee always applies.
    free_delivery_above_paise: Mapped[int | None] = mapped_column(BigInteger)
    min_order_paise: Mapped[int] = mapped_column(BigInteger, server_default="0")
    # Empty: deliver everywhere.
    delivery_pincodes: Mapped[list[str]] = mapped_column(ARRAY(String(10)), server_default="{}")
    # How long a customer has to pay for an online order before it is cancelled.
    payment_window_minutes: Mapped[int] = mapped_column(server_default="15")


class Invitation(TimestampMixin, Base):
    """An offer of a role in a store, made to an email address.

    The person signs in with the identity provider under that address and
    accepts with the invitation's code, which the inviter passes on to them.
    The code means a stranger who registers the address first (if the identity
    provider ever lets an unconfirmed address sign in) still cannot accept.
    The API never creates logins or handles passwords.
    """

    __tablename__ = "invitations"
    __table_args__ = (
        ForeignKeyConstraint(["store_id", "tenant_id"], [Store.id, Store.tenant_id]),
        Index("ix_invitations_store_id", "store_id"),
        Index("ix_invitations_email", "email"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey(Tenant.id))
    store_id: Mapped[UUID] = mapped_column()
    # Always stored in lower case.
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[Role] = mapped_column(
        Enum(
            Role,
            name="invitation_role",
            native_enum=False,
            length=20,
            create_constraint=True,
            values_callable=enum_values,
        )
    )
    invited_by: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # SHA-256 of the one-time code; the code itself is shown once, when inviting.
    code_hash: Mapped[str | None] = mapped_column(String(64))
