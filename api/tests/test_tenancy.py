"""Tenants, stores, roles and, above all, that one tenant cannot see another's data."""

from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.ids import uuid7
from app.modules.identity import service as identity_service
from app.modules.identity.tokens import TokenClaims
from app.modules.tenancy import service
from app.modules.tenancy.models import Membership, Store, Tenant
from app.modules.tenancy.permissions import Role
from tests.conftest import as_user


async def make_tenant(session: AsyncSession, slug: str, owner: str) -> service.CreatedTenant:
    return await service.create_tenant_with_owner(
        session, name=slug.title(), slug=slug, owner_auth_subject=owner
    )


async def add_member(
    session: AsyncSession, tenant: service.CreatedTenant, subject: str, role: Role
) -> UUID:
    user = await identity_service.get_or_create_user(
        session, TokenClaims(subject=subject, phone=None, email=None)
    )
    session.add(
        Membership(tenant_id=tenant.tenant_id, store_id=tenant.store_id, user_id=user.id, role=role)
    )
    await session.flush()
    return user.id


# --- onboarding -------------------------------------------------------------


async def test_onboarding_creates_a_tenant_a_store_and_an_owner(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    created = await make_tenant(db_session, "sat-mart", owner="owner-a")

    response = await api.get("/v1/me/memberships", headers=as_user("owner-a"))

    assert response.status_code == 200
    assert response.json() == [
        {
            "tenant_id": str(created.tenant_id),
            "store_id": str(created.store_id),
            "store_name": "Sat-Mart",
            "store_slug": "sat-mart",
            "role": "owner",
        }
    ]


async def test_a_slug_can_only_be_used_once(db_session: AsyncSession) -> None:
    await make_tenant(db_session, "sat-mart", owner="owner-a")

    with pytest.raises(AppError) as error:
        await make_tenant(db_session, "sat-mart", owner="owner-b")

    assert error.value.status == 409
    assert error.value.code == "tenant.slug_taken"


@pytest.mark.parametrize("slug", ["Sat Mart", "sat_mart", "-sat", "sat--mart", "", "a" * 64])
async def test_a_malformed_slug_is_refused(db_session: AsyncSession, slug: str) -> None:
    with pytest.raises(AppError) as error:
        await make_tenant(db_session, slug, owner="owner-a")

    assert error.value.code == "tenant.invalid_slug"


async def test_a_customer_has_no_memberships(api: AsyncClient) -> None:
    response = await api.get("/v1/me/memberships", headers=as_user("just-a-customer"))

    assert response.json() == []


# --- reading your own store -------------------------------------------------


async def test_a_member_can_read_their_store(api: AsyncClient, db_session: AsyncSession) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")

    response = await api.get(f"/v1/admin/stores/{a.store_id}", headers=as_user("owner-a"))

    assert response.status_code == 200
    assert response.json()["slug"] == "shop-a"
    assert response.json()["timezone"] == "Asia/Kolkata"


async def test_staff_endpoints_need_a_login(api: AsyncClient, db_session: AsyncSession) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")

    response = await api.get(f"/v1/admin/stores/{a.store_id}")

    assert response.status_code == 401


# --- tenant isolation -------------------------------------------------------


async def test_another_tenants_store_looks_like_it_does_not_exist(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await make_tenant(db_session, "shop-a", owner="owner-a")
    b = await make_tenant(db_session, "shop-b", owner="owner-b")

    theirs = await api.get(f"/v1/admin/stores/{b.store_id}", headers=as_user("owner-a"))
    missing = await api.get(f"/v1/admin/stores/{uuid7()}", headers=as_user("owner-a"))

    assert theirs.status_code == 404
    # Identical to a store that truly does not exist, so ids cannot be probed.
    assert theirs.json()["code"] == missing.json()["code"] == "store.not_found"


async def test_another_tenants_members_cannot_be_listed(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    await make_tenant(db_session, "shop-a", owner="owner-a")
    b = await make_tenant(db_session, "shop-b", owner="owner-b")

    response = await api.get(f"/v1/admin/stores/{b.store_id}/members", headers=as_user("owner-a"))

    assert response.status_code == 404


async def test_a_member_list_only_contains_that_stores_people(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")
    b = await make_tenant(db_session, "shop-b", owner="owner-b")
    staff_a = await add_member(db_session, a, "staff-a", Role.STAFF)
    await add_member(db_session, b, "staff-b", Role.STAFF)

    response = await api.get(f"/v1/admin/stores/{a.store_id}/members", headers=as_user("owner-a"))

    assert response.status_code == 200
    assert [member["role"] for member in response.json()] == ["owner", "staff"]
    assert {member["user_id"] for member in response.json()} == {
        str(a.owner_user_id),
        str(staff_a),
    }


async def test_a_customer_cannot_reach_any_store_admin(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")

    response = await api.get(f"/v1/admin/stores/{a.store_id}", headers=as_user("just-a-customer"))

    assert response.status_code == 404


async def test_one_person_can_work_at_two_tenants_and_sees_each_separately(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")
    b = await make_tenant(db_session, "shop-b", owner="owner-b")
    await add_member(db_session, b, "owner-a", Role.DELIVERY)

    memberships = await api.get("/v1/me/memberships", headers=as_user("owner-a"))
    members_of_b = await api.get(
        f"/v1/admin/stores/{b.store_id}/members", headers=as_user("owner-a")
    )

    roles = {m["store_id"]: m["role"] for m in memberships.json()}
    assert roles == {str(a.store_id): "owner", str(b.store_id): "delivery"}
    # Owner at A, but only delivery at B: the role at B is what counts there.
    assert members_of_b.status_code == 403


async def test_a_membership_cannot_point_at_a_store_of_another_tenant(
    db_session: AsyncSession,
) -> None:
    """The database itself refuses a row that mixes two tenants."""
    a = await make_tenant(db_session, "shop-a", owner="owner-a")
    b = await make_tenant(db_session, "shop-b", owner="owner-b")

    db_session.add(
        Membership(
            tenant_id=a.tenant_id, store_id=b.store_id, user_id=a.owner_user_id, role=Role.STAFF
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()


# --- roles ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"),
    [(Role.OWNER, 200), (Role.MANAGER, 200), (Role.STAFF, 403), (Role.DELIVERY, 403)],
)
async def test_only_owners_and_managers_can_list_members(
    api: AsyncClient, db_session: AsyncSession, role: Role, expected: int
) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")
    await add_member(db_session, a, "someone", role)

    response = await api.get(f"/v1/admin/stores/{a.store_id}/members", headers=as_user("someone"))

    assert response.status_code == expected
    if expected == 403:
        assert response.json()["code"] == "auth.forbidden"


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_can_read_its_own_store(
    api: AsyncClient, db_session: AsyncSession, role: Role
) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")
    await add_member(db_session, a, "someone", role)

    response = await api.get(f"/v1/admin/stores/{a.store_id}", headers=as_user("someone"))

    assert response.status_code == 200


# --- switched-off tenants and stores -----------------------------------------


async def test_a_deactivated_store_is_closed_to_its_staff(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")
    await db_session.execute(update(Store).where(Store.id == a.store_id).values(is_active=False))

    store = await api.get(f"/v1/admin/stores/{a.store_id}", headers=as_user("owner-a"))
    memberships = await api.get("/v1/me/memberships", headers=as_user("owner-a"))

    assert store.status_code == 404
    assert memberships.json() == []


async def test_a_deactivated_tenant_is_closed_to_its_staff(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    a = await make_tenant(db_session, "shop-a", owner="owner-a")
    await db_session.execute(update(Tenant).where(Tenant.id == a.tenant_id).values(is_active=False))

    response = await api.get(f"/v1/admin/stores/{a.store_id}", headers=as_user("owner-a"))

    assert response.status_code == 404


async def test_a_malformed_store_id_is_a_validation_error(api: AsyncClient) -> None:
    response = await api.get("/v1/admin/stores/not-a-uuid", headers=as_user("owner-a"))

    assert response.status_code == 422
    assert response.json()["code"] == "request.invalid"
    assert response.json()["errors"][0]["field"] == "path.store_id"
