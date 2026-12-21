"""The shop's owner, staff roles, and who may reach the staff endpoints."""

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.shop import service
from app.modules.shop.models import Membership
from app.modules.shop.permissions import Role
from tests.conftest import as_user
from tests.helpers import add_member, make_shop

# --- the owner --------------------------------------------------------------


async def test_setting_up_the_shop_makes_an_owner(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await make_shop(db_session)

    response = await api.get("/v1/me/staff", headers=as_user("owner-of-sat-mart"))

    assert response.status_code == 200
    assert response.json() == {"role": "owner", "shop_name": "SAT MART"}


async def test_making_an_owner_twice_keeps_one_membership(db_session: AsyncSession) -> None:
    first = await service.make_owner(db_session, auth_subject="owner-a")
    second = await service.make_owner(db_session, auth_subject="owner-a")

    count = await db_session.scalar(select(func.count()).select_from(Membership))
    assert first == second
    assert count == 1


async def test_making_staff_the_owner_promotes_them(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session)
    await add_member(db_session, shop, "sita", Role.STAFF)

    await service.make_owner(db_session, auth_subject="sita")

    response = await api.get("/v1/me/staff", headers=as_user("sita"))
    assert response.json()["role"] == "owner"


async def test_a_customer_has_no_staff_role(api: AsyncClient) -> None:
    response = await api.get("/v1/me/staff", headers=as_user("just-a-customer"))

    assert response.status_code == 200
    assert response.json() is None


async def test_a_person_has_at_most_one_staff_role(db_session: AsyncSession) -> None:
    """The database itself refuses a second membership for the same person."""
    shop = await make_shop(db_session)
    owner_id = await service.make_owner(db_session, auth_subject=shop.owner)

    db_session.add(Membership(user_id=owner_id, role=Role.STAFF))
    with pytest.raises(IntegrityError):
        await db_session.flush()


# --- reaching the staff endpoints -------------------------------------------


async def test_staff_endpoints_need_a_login(api: AsyncClient, db_session: AsyncSession) -> None:
    await make_shop(db_session)

    response = await api.get("/v1/admin/settings")

    assert response.status_code == 401


async def test_a_customer_cannot_reach_the_staff_endpoints(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await make_shop(db_session)

    response = await api.get("/v1/admin/settings", headers=as_user("just-a-customer"))

    assert response.status_code == 403
    assert response.json()["code"] == "auth.forbidden"


async def test_the_member_list_shows_everyone_on_the_staff(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session)
    await add_member(db_session, shop, "sita", Role.STAFF)

    response = await api.get("/v1/admin/members", headers=as_user(shop.owner))

    assert response.status_code == 200
    assert [member["role"] for member in response.json()] == ["owner", "staff"]


# --- roles ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"),
    [(Role.OWNER, 200), (Role.MANAGER, 200), (Role.STAFF, 403), (Role.DELIVERY, 403)],
)
async def test_only_owners_and_managers_can_list_members(
    api: AsyncClient, db_session: AsyncSession, role: Role, expected: int
) -> None:
    shop = await make_shop(db_session)
    await add_member(db_session, shop, "someone", role)

    response = await api.get("/v1/admin/members", headers=as_user("someone"))

    assert response.status_code == expected
    if expected == 403:
        assert response.json()["code"] == "auth.forbidden"


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_can_read_the_shop_settings(
    api: AsyncClient, db_session: AsyncSession, role: Role
) -> None:
    shop = await make_shop(db_session)
    await add_member(db_session, shop, "someone", role)

    response = await api.get("/v1/admin/settings", headers=as_user("someone"))

    assert response.status_code == 200
    assert response.json()["name"] == "SAT MART"
    assert response.json()["timezone"] == "Asia/Kolkata"
