from datetime import datetime, time
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Time,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin, enum_values
from app.core.ids import uuid7
from app.modules.identity.models import User
from app.modules.shop.permissions import Role

# The one row of `shop_settings`.
SHOP_ROW = 1


class ShopSettings(TimestampMixin, Base):
    """The shop: its name and how it takes orders. One row, always id 1.

    The table may be empty (a fresh database); the API then uses the defaults
    and creates the row on the first change.
    """

    __tablename__ = "shop_settings"
    __table_args__ = (
        CheckConstraint(f"id = {SHOP_ROW}", name="single_row"),
        CheckConstraint("delivery_fee_paise >= 0", name="delivery_fee_not_negative"),
        CheckConstraint("min_order_paise >= 0", name="min_order_not_negative"),
        CheckConstraint("payment_window_minutes BETWEEN 5 AND 120", name="payment_window_in_range"),
        CheckConstraint("opens_at <> closes_at", name="hours_not_empty"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=SHOP_ROW)
    name: Mapped[str] = mapped_column(String(200), server_default="SAT MART")
    timezone: Mapped[str] = mapped_column(String(64), server_default="Asia/Kolkata")
    phone: Mapped[str | None] = mapped_column(String(32))
    address: Mapped[str | None] = mapped_column(String(500))
    is_open: Mapped[bool] = mapped_column(server_default=true())
    # Opening hours in `timezone`, the same every day. Orders placed outside
    # them are still taken, and wait for the shop to open.
    opens_at: Mapped[time] = mapped_column(Time, server_default="10:00")
    closes_at: Mapped[time] = mapped_column(Time, server_default="22:00")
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


class Membership(TimestampMixin, Base):
    """A user's staff role at the shop. Customers have no membership."""

    __tablename__ = "memberships"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), unique=True)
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


class Invitation(TimestampMixin, Base):
    """An offer of a staff role, made to a mobile number.

    The person signs in with the identity provider under that number (confirmed
    by an SMS code) and accepts with the invitation's code, which the inviter
    passes on to them. The code means a stranger who somehow signs in with the
    number first still cannot accept. The API never creates logins or handles
    passwords.
    """

    __tablename__ = "invitations"
    __table_args__ = (Index("ix_invitations_phone", "phone"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid7)
    # Always +91 and ten digits (app.core.phone). Empty only on invitations
    # made to an email address before staff signed in by phone; none of those
    # is still open.
    phone: Mapped[str | None] = mapped_column(String(13))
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
