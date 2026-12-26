"""Changing roles, removing staff, and inviting new people by mobile number."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError
from app.modules.identity.models import User
from app.modules.shop import members
from app.modules.shop.context import StaffContext
from app.modules.shop.models import Invitation, Membership
from app.modules.shop.permissions import Role
from tests.conftest import FakeTokenVerifier, as_user
from tests.helpers import Shop, add_member, make_shop


async def user_id(session: AsyncSession, subject: str) -> UUID:
    found = await session.scalar(select(User.id).where(User.auth_subject == subject))
    assert found is not None
    return found


async def roles(api: AsyncClient, shop: Shop) -> dict[str | None, str]:
    response = await api.get(f"{shop.admin}/members", headers=as_user(shop.owner))
    assert response.status_code == 200, response.text
    return {member["user_id"]: member["role"] for member in response.json()}


async def staffed_shop(session: AsyncSession, slug: str = "sat-mart") -> Shop:
    shop = await make_shop(session, slug)
    await add_member(session, shop, f"sita-{slug}", Role.STAFF)
    await add_member(session, shop, f"meena-{slug}", Role.MANAGER)
    return shop


# --- roles ------------------------------------------------------------------


async def test_the_owner_changes_a_persons_role(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await staffed_shop(db_session)
    sita = await user_id(db_session, "sita-sat-mart")
    url = f"{shop.admin}/members/{sita}"

    response = await api.patch(url, json={"role": "delivery"}, headers=as_user(shop.owner))

    assert (response.status_code, response.json()) == (
        200,
        {"user_id": str(sita), "role": "delivery"},
    )
    assert (await roles(api, shop))[str(sita)] == "delivery"
    # Her access changed with it.
    assert (
        await api.get(f"{shop.admin}/orders", headers=as_user("sita-sat-mart"))
    ).status_code == 403
    assert (
        await api.patch(url, json={"role": "boss"}, headers=as_user(shop.owner))
    ).status_code == 422


async def test_only_the_owner_manages_staff(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await staffed_shop(db_session)
    sita = await user_id(db_session, "sita-sat-mart")
    url = f"{shop.admin}/members/{sita}"

    for subject in ("meena-sat-mart", "sita-sat-mart"):
        me = as_user(subject)
        assert (await api.patch(url, json={"role": "owner"}, headers=me)).status_code == 403
        assert (await api.delete(url, headers=me)).status_code == 403
        assert (await api.get(f"{shop.admin}/invitations", headers=me)).status_code == 403
        invited = await api.post(
            f"{shop.admin}/invitations", json={"phone": "9876500000", "role": "owner"}, headers=me
        )
        assert invited.status_code == 403
    assert (await api.patch(url, json={"role": "owner"})).status_code == 401
    assert (await roles(api, shop))[str(sita)] == "staff"
    assert list(await db_session.scalars(select(Invitation))) == []


async def test_nobody_changes_or_removes_their_own_access(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await staffed_shop(db_session)
    owner = await user_id(db_session, shop.owner)
    url = f"{shop.admin}/members/{owner}"

    changed = await api.patch(url, json={"role": "staff"}, headers=as_user(shop.owner))
    removed = await api.delete(url, headers=as_user(shop.owner))

    assert (changed.status_code, changed.json()["code"]) == (409, "member.cannot_change_self")
    assert (removed.status_code, removed.json()["code"]) == (409, "member.cannot_change_self")
    assert (await roles(api, shop))[str(owner)] == "owner"


async def test_the_shop_always_keeps_an_owner(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await staffed_shop(db_session)
    owner = await user_id(db_session, shop.owner)
    meena = await user_id(db_session, "meena-sat-mart")
    # Not reachable through the API today (only owners manage staff, and nobody
    # changes themselves), so the rule is checked where it lives.
    as_meena = StaffContext(user_id=meena, role=Role.MANAGER)

    for change in (
        members.change_role(db_session, as_meena, owner, Role.STAFF),
        members.remove_member(db_session, as_meena, owner),
    ):
        with pytest.raises(AppError) as refused:
            await change
        assert refused.value.code == "member.last_owner"

    # With a second owner, either may step the other down.
    await add_member(db_session, shop, "second-owner", Role.OWNER)
    second = await user_id(db_session, "second-owner")
    demoted = await api.patch(
        f"{shop.admin}/members/{owner}", json={"role": "manager"}, headers=as_user("second-owner")
    )
    assert demoted.status_code == 200
    assert (await api.get(f"{shop.admin}/members", headers=as_user(shop.owner))).status_code == 200
    back = await api.patch(
        f"{shop.admin}/members/{second}", json={"role": "staff"}, headers=as_user(shop.owner)
    )
    assert back.status_code == 403


async def test_removing_someone_ends_their_staff_access(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await staffed_shop(db_session)
    sita = await user_id(db_session, "sita-sat-mart")

    response = await api.delete(f"{shop.admin}/members/{sita}", headers=as_user(shop.owner))

    assert response.status_code == 204
    assert str(sita) not in await roles(api, shop)
    assert (
        await api.get(f"{shop.admin}/orders", headers=as_user("sita-sat-mart"))
    ).status_code == 403
    # Her login still exists; she is simply a customer now.
    assert (await api.get("/v1/me", headers=as_user("sita-sat-mart"))).status_code == 200
    again = await api.delete(f"{shop.admin}/members/{sita}", headers=as_user(shop.owner))
    assert (again.status_code, again.json()["code"]) == (404, "member.not_found")


async def test_an_unknown_person_cannot_be_changed(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await staffed_shop(db_session)
    owner = as_user(shop.owner)

    unknown = await api.patch(
        f"{shop.admin}/members/{uuid4()}", json={"role": "staff"}, headers=owner
    )

    assert (unknown.status_code, unknown.json()["code"]) == (404, "member.not_found")


# --- invitations ------------------------------------------------------------


async def invite(api: AsyncClient, shop: Shop, phone: str, role: str = "staff") -> Any:
    return await api.post(
        f"{shop.admin}/invitations",
        json={"phone": phone, "role": role},
        headers=as_user(shop.owner),
    )


async def test_someone_invited_by_phone_joins_with_the_offered_role(
    api: AsyncClient, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    shop = await staffed_shop(db_session)
    # Supabase puts the number in tokens without the "+".
    verifier.phones["kiran"] = "919876543210"
    kiran = as_user("kiran")

    created = await invite(api, shop, " 098765-43210 ", "delivery")

    assert created.status_code == 201
    invitation = created.json()
    assert (invitation["phone"], invitation["role"]) == ("+919876543210", "delivery")
    expires = datetime.fromisoformat(invitation["expires_at"])
    assert timedelta(days=13) < expires - datetime.now(UTC) < timedelta(days=15)
    listed = (await api.get(f"{shop.admin}/invitations", headers=as_user(shop.owner))).json()
    assert [row["id"] for row in listed] == [invitation["id"]]
    # Nothing has changed for Kiran yet.
    assert (await api.get(f"{shop.admin}/deliveries", headers=kiran)).status_code == 403

    mine = (await api.get("/v1/me/invitations", headers=kiran)).json()
    assert mine == [
        {
            "id": invitation["id"],
            "shop_name": "SAT MART",
            "role": "delivery",
            "expires_at": invitation["expires_at"],
        }
    ]
    accepted = await api.post(
        f"/v1/me/invitations/{invitation['id']}/accept",
        json={"code": invitation["code"]},
        headers=kiran,
    )

    assert (accepted.status_code, accepted.json()) == (200, {"role": "delivery"})
    assert (await api.get(f"{shop.admin}/deliveries", headers=kiran)).status_code == 200
    assert (await api.get(f"{shop.admin}/orders", headers=kiran)).status_code == 403
    # Used up.
    assert (await api.get("/v1/me/invitations", headers=kiran)).json() == []
    assert (await api.get(f"{shop.admin}/invitations", headers=as_user(shop.owner))).json() == []
    again = await api.post(
        f"/v1/me/invitations/{invitation['id']}/accept",
        json={"code": invitation["code"]},
        headers=kiran,
    )
    assert (again.status_code, again.json()["code"]) == (404, "invitation.not_found")
    assert (await invite(api, shop, "9876543210")).json()["code"] == "member.exists"


async def test_an_invitation_is_only_for_the_number_it_names(
    api: AsyncClient, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    shop = await staffed_shop(db_session)
    verifier.phones["mallory"] = "919123456780"
    # A login with an email address and no number.
    verifier.emails["email-only-user"] = "kiran@example.in"
    invitation = (await invite(api, shop, "9876543210", "owner")).json()
    accept = f"/v1/me/invitations/{invitation['id']}/accept"

    # Another number, no number at all, and no login.
    for subject in ("mallory", "email-only-user"):
        me = as_user(subject)
        assert (await api.get("/v1/me/invitations", headers=me)).json() == []
        assert (
            await api.post(accept, json={"code": invitation["code"]}, headers=me)
        ).status_code == 404
    assert (await api.get("/v1/me/invitations")).status_code == 401
    assert (await api.post(accept, json={"code": invitation["code"]})).status_code == 401

    assert len(list(await db_session.scalars(select(Membership)))) == 3
    row = await db_session.get(Invitation, UUID(invitation["id"]))
    assert row is not None and row.accepted_at is None


async def test_an_invitation_that_expired_or_was_cancelled_is_worthless(
    api: AsyncClient, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    shop = await staffed_shop(db_session)
    verifier.phones["kiran"] = "919876543210"
    kiran = as_user("kiran")
    expired = (await invite(api, shop, "9876543210")).json()
    row = await db_session.get(Invitation, UUID(expired["id"]))
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.flush()

    assert (await api.get("/v1/me/invitations", headers=kiran)).json() == []
    assert (
        await api.post(
            f"/v1/me/invitations/{expired['id']}/accept",
            json={"code": expired["code"]},
            headers=kiran,
        )
    ).status_code == 404
    assert (await api.get(f"{shop.admin}/invitations", headers=as_user(shop.owner))).json() == []

    cancelled = (await invite(api, shop, "9876543210")).json()
    url = f"{shop.admin}/invitations/{cancelled['id']}"
    # Only someone who manages staff can cancel it.
    stranger = await api.delete(url, headers=as_user("sita-sat-mart"))
    assert stranger.status_code == 403
    assert len((await api.get("/v1/me/invitations", headers=kiran)).json()) == 1
    assert (await api.delete(url, headers=as_user(shop.owner))).status_code == 204
    assert (await api.delete(url, headers=as_user(shop.owner))).status_code == 404

    assert (await api.get("/v1/me/invitations", headers=kiran)).json() == []
    assert (
        await api.post(
            f"/v1/me/invitations/{cancelled['id']}/accept",
            json={"code": cancelled["code"]},
            headers=kiran,
        )
    ).status_code == 404
    assert (await api.get(f"{shop.admin}/settings", headers=kiran)).status_code == 403
    assert len(list(await db_session.scalars(select(Membership)))) == 3


async def test_inviting_the_same_number_again_replaces_the_earlier_offer(
    api: AsyncClient, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    shop = await staffed_shop(db_session)
    verifier.phones["kiran"] = "919876543210"
    kiran = as_user("kiran")
    first = (await invite(api, shop, "9876543210", "owner")).json()

    second = (await invite(api, shop, "+91 98765 43210", "staff")).json()

    mine = (await api.get("/v1/me/invitations", headers=kiran)).json()
    assert [(row["id"], row["role"]) for row in mine] == [(second["id"], "staff")]
    assert (
        await api.post(
            f"/v1/me/invitations/{first['id']}/accept", json={"code": first["code"]}, headers=kiran
        )
    ).status_code == 404
    accepted = await api.post(
        f"/v1/me/invitations/{second['id']}/accept", json={"code": second["code"]}, headers=kiran
    )
    assert accepted.json()["role"] == "staff"


async def test_invitations_are_checked(
    api: AsyncClient, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    shop = await staffed_shop(db_session)
    verifier.phones["sita-sat-mart"] = "919811111111"
    await api.get("/v1/me", headers=as_user("sita-sat-mart"))

    # Not a number, a landline, too short, an email address, nothing.
    for bad in ("not-a-number", "0792345678", "98765", "sita@example.in", ""):
        assert (await invite(api, shop, bad)).status_code == 422, bad
    assert (await invite(api, shop, "9876500000", "king")).status_code == 422
    already = await invite(api, shop, "+91 98111 11111")
    assert (already.status_code, already.json()["code"]) == (409, "member.exists")

    for n in range(members.MAX_PENDING_INVITATIONS):
        db_session.add(
            Invitation(
                phone=f"+9190000000{n:02d}",
                role=Role.STAFF,
                invited_by=await user_id(db_session, shop.owner),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
    await db_session.flush()
    full = await invite(api, shop, "9999999999")
    assert (full.status_code, full.json()["code"]) == (409, "invitation.too_many")
    # Re-inviting someone already on the list is still possible.
    assert (await invite(api, shop, "9000000003", "manager")).status_code == 201


async def test_accepting_does_not_change_the_role_of_someone_who_already_works_there(
    api: AsyncClient, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    shop = await staffed_shop(db_session)
    invitation = (await invite(api, shop, "9000000001", "staff")).json()
    # The owner turns out to use that number.
    verifier.phones[shop.owner] = "919000000001"

    accepted = await api.post(
        f"/v1/me/invitations/{invitation['id']}/accept",
        json={"code": invitation["code"]},
        headers=as_user(shop.owner),
    )

    assert accepted.json() == {"role": "owner"}
    assert len(list(await db_session.scalars(select(Membership)))) == 3


# --- the user's own name ----------------------------------------------------


async def test_a_user_sets_their_own_name(api: AsyncClient, db_session: AsyncSession) -> None:
    me = as_user("asha")

    response = await api.patch("/v1/me", json={"full_name": "  Asha Patel "}, headers=me)

    assert response.status_code == 200
    assert response.json()["full_name"] == "Asha Patel"
    assert (await api.get("/v1/me", headers=me)).json()["full_name"] == "Asha Patel"
    assert (await api.get("/v1/me", headers=as_user("bina"))).json()["full_name"] is None
    for bad in ({"full_name": "   "}, {"full_name": "x" * 201}, {}):
        assert (await api.patch("/v1/me", json=bad, headers=me)).status_code == 422
    assert (await api.patch("/v1/me", json={"full_name": None}, headers=me)).json()[
        "full_name"
    ] is None
    assert (await api.patch("/v1/me", json={"full_name": "X"})).status_code == 401


async def test_accepting_needs_the_invitation_code(
    api: AsyncClient, db_session: AsyncSession, verifier: FakeTokenVerifier
) -> None:
    """Someone who signed in with the invited number first, without the code the
    owner passed on to the real person, cannot take the role."""
    shop = await staffed_shop(db_session)
    verifier.phones["impostor"] = "919876543210"
    invitation = (await invite(api, shop, "9876543210", "owner")).json()
    accept = f"/v1/me/invitations/{invitation['id']}/accept"
    impostor = as_user("impostor")

    for body in ({"code": "guess"}, {"code": invitation["code"] + "x"}):
        wrong = await api.post(accept, json=body, headers=impostor)
        assert (wrong.status_code, wrong.json()["code"]) == (422, "invitation.wrong_code")
    assert (await api.post(accept, headers=impostor)).status_code == 422  # no code at all

    row = await db_session.get(Invitation, UUID(invitation["id"]))
    assert row is not None and row.accepted_at is None
    assert row.code_hash is not None and invitation["code"] not in row.code_hash
    listed = (await api.get(f"{shop.admin}/invitations", headers=as_user(shop.owner))).json()
    assert "code" not in listed[0]  # shown once, when inviting


async def test_the_invitation_gives_a_link_when_the_dashboard_address_is_known(
    api: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = await staffed_shop(db_session)
    assert (await invite(api, shop, "9000000011")).json()["accept_url"] is None

    monkeypatch.setattr(get_settings(), "dashboard_url", "https://dash.example.in/")
    created = (await invite(api, shop, "9000000012")).json()
    assert created["accept_url"] == f"https://dash.example.in/?invite={created['code']}"
