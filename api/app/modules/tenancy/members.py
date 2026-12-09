"""Who works at a store: changing roles, removing people, inviting new ones.

New staff are invited by email address. They sign in with the identity
provider under that address and accept; the API never creates logins or
handles passwords. This relies on the provider only putting a confirmed email
address in its tokens.
"""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import ColumnElement, and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.errors import AppError, conflict, not_found
from app.modules.identity.deps import CurrentUser
from app.modules.identity.models import User
from app.modules.tenancy.context import StoreContext, require
from app.modules.tenancy.models import Invitation, Membership, Store, Tenant
from app.modules.tenancy.permissions import Permission, Role

router = APIRouter(tags=["tenancy"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
Manager = Annotated[StoreContext, Depends(require(Permission.MEMBERS_MANAGE))]

INVITATION_LASTS = timedelta(days=14)
MAX_PENDING_INVITATIONS = 50

# --- members ----------------------------------------------------------------


class RoleChange(BaseModel):
    role: Role


class MemberOut(BaseModel):
    user_id: UUID
    role: Role


async def _lock_member(session: AsyncSession, context: StoreContext, user_id: UUID) -> Membership:
    """Locks all of the store's memberships, so two changes at once cannot
    together leave the store without an owner."""
    members = await session.scalars(
        select(Membership)
        .where(Membership.tenant_id == context.tenant_id, Membership.store_id == context.store_id)
        .order_by(Membership.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    rows = list(members)
    target = next((row for row in rows if row.user_id == user_id), None)
    if target is None:
        raise not_found("member")
    if user_id == context.user_id:
        raise conflict("member.cannot_change_self", "You cannot change your own access")
    owners = [row for row in rows if row.role is Role.OWNER]
    if target.role is Role.OWNER and len(owners) == 1:
        raise conflict("member.last_owner", "A store needs at least one owner")
    return target


async def change_role(
    session: AsyncSession, context: StoreContext, user_id: UUID, role: Role
) -> Membership:
    target = await _lock_member(session, context, user_id)
    target.role = role
    await session.flush()
    return target


async def remove_member(session: AsyncSession, context: StoreContext, user_id: UUID) -> None:
    await session.delete(await _lock_member(session, context, user_id))
    await session.flush()


@router.patch("/admin/stores/{store_id}/members/{user_id}")
async def change_member_role(
    context: Manager, user_id: UUID, change: RoleChange, session: Session
) -> MemberOut:
    member = await change_role(session, context, user_id, change.role)
    return MemberOut(user_id=member.user_id, role=member.role)


@router.delete("/admin/stores/{store_id}/members/{user_id}", status_code=204)
async def remove_store_member(context: Manager, user_id: UUID, session: Session) -> None:
    """Takes away the person's access to this store. Their login is not touched."""
    await remove_member(session, context, user_id)


# --- invitations ------------------------------------------------------------


class InvitationIn(BaseModel):
    email: Annotated[str, Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
    role: Role

    @field_validator("email", mode="before")
    @classmethod
    def _tidy(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    role: Role
    expires_at: datetime
    created_at: datetime


class InvitationCreated(InvitationOut):
    # Shown once. Pass it on to the person: they need it to accept.
    code: str
    # The dashboard address with the code, when DASHBOARD_URL is set.
    accept_url: str | None


class AcceptIn(BaseModel):
    code: Annotated[str, Field(min_length=1, max_length=100)]


class MyInvitation(BaseModel):
    id: UUID
    store_id: UUID
    store_name: str
    role: Role
    expires_at: datetime


class AcceptedInvitation(BaseModel):
    store_id: UUID
    role: Role


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()


def _pending() -> ColumnElement[bool]:
    return and_(
        Invitation.accepted_at.is_(None),
        Invitation.revoked_at.is_(None),
        Invitation.expires_at > func.now(),
    )


def _of_store(context: StoreContext) -> ColumnElement[bool]:
    return and_(Invitation.tenant_id == context.tenant_id, Invitation.store_id == context.store_id)


@router.post("/admin/stores/{store_id}/invitations", status_code=201)
async def invite(
    context: Manager,
    data: InvitationIn,
    session: Session,
    settings: Annotated[Settings, Depends(get_settings)],
) -> InvitationCreated:
    """Offers a role to an email address. No email is sent: send the person the
    `accept_url` (or the `code`). They sign in to the dashboard with that address
    and accept with the code, which is not shown again.

    Inviting the same address again replaces the earlier invitation.
    """
    already_member = await session.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == context.tenant_id,
            Membership.store_id == context.store_id,
            func.lower(User.email) == data.email,
        )
    )
    if already_member is not None:
        raise conflict("member.exists", "That person already works at this store")
    await session.execute(
        update(Invitation)
        .where(_of_store(context), _pending(), Invitation.email == data.email)
        .values(revoked_at=func.now())
    )
    waiting = await session.scalar(
        select(func.count()).select_from(Invitation).where(_of_store(context), _pending())
    )
    if (waiting or 0) >= MAX_PENDING_INVITATIONS:
        raise AppError(
            409,
            "invitation.too_many",
            "Too many invitations are waiting",
            "Cancel some that are no longer needed.",
        )
    code = secrets.token_urlsafe(12)
    invitation = Invitation(
        code_hash=_hash_code(code),
        tenant_id=context.tenant_id,
        store_id=context.store_id,
        email=data.email,
        role=data.role,
        invited_by=context.user_id,
        expires_at=datetime.now(UTC) + INVITATION_LASTS,
    )
    session.add(invitation)
    await session.flush()
    await session.refresh(invitation)
    dashboard = settings.dashboard_url
    return InvitationCreated(
        **InvitationOut.model_validate(invitation).model_dump(),
        code=code,
        accept_url=f"{dashboard.rstrip('/')}/?invite={code}" if dashboard else None,
    )


@router.get("/admin/stores/{store_id}/invitations")
async def list_invitations(context: Manager, session: Session) -> list[InvitationOut]:
    """Invitations that are still waiting to be accepted."""
    rows = await session.scalars(
        select(Invitation).where(_of_store(context), _pending()).order_by(Invitation.id.desc())
    )
    return [InvitationOut.model_validate(row) for row in rows]


@router.delete("/admin/stores/{store_id}/invitations/{invitation_id}", status_code=204)
async def cancel_invitation(context: Manager, invitation_id: UUID, session: Session) -> None:
    cancelled = await session.execute(
        update(Invitation)
        .where(_of_store(context), _pending(), Invitation.id == invitation_id)
        .values(revoked_at=func.now())
        .returning(Invitation.id)
    )
    if cancelled.first() is None:
        raise not_found("invitation")


def _for_me(user: User) -> ColumnElement[bool]:
    return and_(_pending(), Invitation.email == (user.email or "").strip().lower())


@router.get("/me/invitations")
async def list_my_invitations(user: CurrentUser, session: Session) -> list[MyInvitation]:
    """Stores that have invited the signed-in user's email address."""
    if not user.email:
        return []
    rows = await session.execute(
        select(Invitation, Store)
        .join(Store, Store.id == Invitation.store_id)
        .join(Tenant, Tenant.id == Invitation.tenant_id)
        .where(_for_me(user), Store.is_active, Tenant.is_active)
        .order_by(Invitation.id.desc())
    )
    return [
        MyInvitation(
            id=invitation.id,
            store_id=store.id,
            store_name=store.name,
            role=invitation.role,
            expires_at=invitation.expires_at,
        )
        for invitation, store in rows.all()
    ]


@router.post("/me/invitations/{invitation_id}/accept")
async def accept_invitation(
    user: CurrentUser, invitation_id: UUID, data: AcceptIn, session: Session
) -> AcceptedInvitation:
    """Joins the store with the role that was offered, given the invitation's code."""
    invitation = (
        await session.scalar(
            select(Invitation)
            .where(_for_me(user), Invitation.id == invitation_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user.email
        else None
    )
    if invitation is None:
        raise not_found("invitation")
    if invitation.code_hash is None or not hmac.compare_digest(
        invitation.code_hash, _hash_code(data.code)
    ):
        raise AppError(
            422,
            "invitation.wrong_code",
            "That invitation code is not right",
            "Use the code or link from the person who invited you.",
        )
    invitation.accepted_at = datetime.now(UTC)
    membership = await session.scalar(
        select(Membership).where(
            Membership.store_id == invitation.store_id, Membership.user_id == user.id
        )
    )
    if membership is None:
        membership = Membership(
            tenant_id=invitation.tenant_id,
            store_id=invitation.store_id,
            user_id=user.id,
            role=invitation.role,
        )
        session.add(membership)
    # Someone who already works there keeps the role they have.
    await session.flush()
    return AcceptedInvitation(store_id=membership.store_id, role=membership.role)
