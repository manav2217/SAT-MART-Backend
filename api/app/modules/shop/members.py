"""Who works at the shop: changing roles, removing people, inviting new ones.

New staff are invited by mobile number. They sign in to the dashboard with
that number and accept; the API never creates logins or handles passwords.
This relies on the provider only putting a number confirmed by an SMS code in
its tokens.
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
from app.core.phone import india_mobile
from app.modules.identity.deps import CurrentUser
from app.modules.identity.models import User
from app.modules.shop import rules
from app.modules.shop.context import StaffContext, require
from app.modules.shop.models import Invitation, Membership
from app.modules.shop.permissions import Permission, Role

router = APIRouter(tags=["shop"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
Manager = Annotated[StaffContext, Depends(require(Permission.MEMBERS_MANAGE))]

INVITATION_LASTS = timedelta(days=14)
MAX_PENDING_INVITATIONS = 50

# --- members ----------------------------------------------------------------


class RoleChange(BaseModel):
    role: Role


class MemberOut(BaseModel):
    user_id: UUID
    role: Role


async def _lock_member(session: AsyncSession, context: StaffContext, user_id: UUID) -> Membership:
    """Locks all memberships, so two changes at once cannot together leave
    the shop without an owner."""
    members = await session.scalars(
        select(Membership)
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
        raise conflict("member.last_owner", "The shop needs at least one owner")
    return target


async def change_role(
    session: AsyncSession, context: StaffContext, user_id: UUID, role: Role
) -> Membership:
    target = await _lock_member(session, context, user_id)
    target.role = role
    await session.flush()
    return target


async def remove_member(session: AsyncSession, context: StaffContext, user_id: UUID) -> None:
    await session.delete(await _lock_member(session, context, user_id))
    await session.flush()


@router.patch("/admin/members/{user_id}")
async def change_member_role(
    context: Manager, user_id: UUID, change: RoleChange, session: Session
) -> MemberOut:
    member = await change_role(session, context, user_id, change.role)
    return MemberOut(user_id=member.user_id, role=member.role)


@router.delete("/admin/members/{user_id}", status_code=204)
async def remove_staff_member(context: Manager, user_id: UUID, session: Session) -> None:
    """Takes away the person's staff access. Their login is not touched."""
    await remove_member(session, context, user_id)


# --- invitations ------------------------------------------------------------


class InvitationIn(BaseModel):
    # An Indian mobile number in any usual form; kept as +91 and ten digits.
    phone: Annotated[str, Field(max_length=20)]
    role: Role

    @field_validator("phone")
    @classmethod
    def _mobile(cls, value: str) -> str:
        phone = india_mobile(value)
        if phone is None:
            raise ValueError("must be a 10-digit Indian mobile number")
        return phone


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    phone: str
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
    shop_name: str
    role: Role
    expires_at: datetime


class AcceptedInvitation(BaseModel):
    role: Role


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()


def _pending() -> ColumnElement[bool]:
    return and_(
        Invitation.accepted_at.is_(None),
        Invitation.revoked_at.is_(None),
        Invitation.expires_at > func.now(),
    )


@router.post("/admin/invitations", status_code=201)
async def invite(
    context: Manager,
    data: InvitationIn,
    session: Session,
    settings: Annotated[Settings, Depends(get_settings)],
) -> InvitationCreated:
    """Offers a role to a mobile number. Nothing is sent: send the person the
    `accept_url` (or the `code`), for example on WhatsApp. They sign in to the
    dashboard with that number and accept with the code, which is not shown again.

    Inviting the same number again replaces the earlier invitation.
    """
    member_phones = await session.scalars(
        select(User.phone).join(Membership, Membership.user_id == User.id)
    )
    if data.phone in {india_mobile(phone) for phone in member_phones}:
        raise conflict("member.exists", "That person already works at the shop")
    await session.execute(
        update(Invitation)
        .where(_pending(), Invitation.phone == data.phone)
        .values(revoked_at=func.now())
    )
    waiting = await session.scalar(select(func.count()).select_from(Invitation).where(_pending()))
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
        phone=data.phone,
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


@router.get("/admin/invitations")
async def list_invitations(_: Manager, session: Session) -> list[InvitationOut]:
    """Invitations that are still waiting to be accepted."""
    rows = await session.scalars(
        select(Invitation).where(_pending()).order_by(Invitation.id.desc())
    )
    return [InvitationOut.model_validate(row) for row in rows]


@router.delete("/admin/invitations/{invitation_id}", status_code=204)
async def cancel_invitation(_: Manager, invitation_id: UUID, session: Session) -> None:
    cancelled = await session.execute(
        update(Invitation)
        .where(_pending(), Invitation.id == invitation_id)
        .values(revoked_at=func.now())
        .returning(Invitation.id)
    )
    if cancelled.first() is None:
        raise not_found("invitation")


def _for_me(phone: str) -> ColumnElement[bool]:
    return and_(_pending(), Invitation.phone == phone)


@router.get("/me/invitations")
async def list_my_invitations(user: CurrentUser, session: Session) -> list[MyInvitation]:
    """Invitations waiting for the signed-in user's mobile number."""
    phone = india_mobile(user.phone)
    if phone is None:
        return []
    rows = await session.scalars(
        select(Invitation).where(_for_me(phone)).order_by(Invitation.id.desc())
    )
    shop_name = (await rules.get_rules(session)).name
    return [
        MyInvitation(
            id=invitation.id,
            shop_name=shop_name,
            role=invitation.role,
            expires_at=invitation.expires_at,
        )
        for invitation in rows
    ]


@router.post("/me/invitations/{invitation_id}/accept")
async def accept_invitation(
    user: CurrentUser, invitation_id: UUID, data: AcceptIn, session: Session
) -> AcceptedInvitation:
    """Joins the shop's staff with the role that was offered, given the invitation's code."""
    phone = india_mobile(user.phone)
    invitation = (
        await session.scalar(
            select(Invitation)
            .where(_for_me(phone), Invitation.id == invitation_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if phone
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
    membership = await session.scalar(select(Membership).where(Membership.user_id == user.id))
    if membership is None:
        membership = Membership(user_id=user.id, role=invitation.role)
        session.add(membership)
    # Someone who already works there keeps the role they have.
    await session.flush()
    return AcceptedInvitation(role=membership.role)
