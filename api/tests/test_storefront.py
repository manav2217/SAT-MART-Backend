"""Shop settings and the customer's address book."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.shop.permissions import Role
from tests.conftest import as_user
from tests.helpers import add_member, make_shop

HOME = {
    "recipient_name": "Asha Patel",
    "phone": "9876543210",
    "line1": "12 Station Road",
    "city": "Anand",
    "pincode": "388001",
}

# --- shop settings ----------------------------------------------------------


async def test_a_new_shop_takes_orders_with_sensible_defaults(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.get(shop.public)

    assert response.status_code == 200
    body = response.json()
    # Whether it is open depends on the time of day; see test_opening_hours.
    assert isinstance(body.pop("open_now"), bool)
    body.pop("next_opening_at")
    assert body == {
        "name": "SAT MART",
        "rules": {
            "phone": None,
            "address": None,
            "is_open": True,
            "opens_at": "10:00:00",
            "closes_at": "22:00:00",
            "delivery_enabled": True,
            "pickup_enabled": True,
            "cod_enabled": True,
            "online_payment_enabled": True,
            "delivery_fee_paise": 0,
            "free_delivery_above_paise": None,
            "min_order_paise": 0,
            "delivery_pincodes": [],
            "payment_window_minutes": 15,
        },
    }


async def test_an_owner_changes_how_the_shop_takes_orders(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    headers = as_user(shop.owner)

    first = await api.patch(
        f"{shop.admin}/settings",
        json={
            "delivery_fee_paise": 2000,
            "free_delivery_above_paise": 49900,
            "delivery_pincodes": ["388001", "388120"],
            "phone": "02692 123456",
        },
        headers=headers,
    )
    second = await api.patch(
        f"{shop.admin}/settings",
        json={"is_open": False, "free_delivery_above_paise": None},
        headers=headers,
    )

    assert first.status_code == 200
    assert first.json()["free_delivery_above_paise"] == 49900
    rules = (await api.get(shop.public)).json()["rules"]
    assert second.json() == rules | {"name": "SAT MART", "timezone": "Asia/Kolkata"}
    # Only what was sent changed.
    assert (rules["is_open"], rules["free_delivery_above_paise"]) == (False, None)
    assert (rules["delivery_fee_paise"], rules["delivery_pincodes"]) == (2000, ["388001", "388120"])
    assert (await api.get(f"{shop.admin}/settings", headers=headers)).json() == second.json()


async def test_an_owner_renames_the_shop(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session)

    response = await api.patch(
        f"{shop.admin}/settings", json={"name": "  Sat Mart Anand "}, headers=as_user(shop.owner)
    )

    assert response.json()["name"] == "Sat Mart Anand"
    assert (await api.get(shop.public)).json()["name"] == "Sat Mart Anand"


@pytest.mark.parametrize(
    "patch",
    [
        {"delivery_fee_paise": -1},
        {"is_open": None},
        {"delivery_pincodes": ["3880"]},
        {"delivery_pincodes": ["38800A"]},
        {"payment_window_minutes": 1},
        {"payment_window_minutes": 500},
        {"name": ""},
        {"name": None},
    ],
)
async def test_malformed_settings_are_refused(
    api: AsyncClient, db_session: AsyncSession, patch: dict[str, Any]
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.patch(f"{shop.admin}/settings", json=patch, headers=as_user(shop.owner))

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("role", "may_change"),
    [(Role.OWNER, True), (Role.MANAGER, True), (Role.STAFF, False), (Role.DELIVERY, False)],
)
async def test_who_may_change_settings(
    api: AsyncClient, db_session: AsyncSession, role: Role, may_change: bool
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await add_member(db_session, shop, "member", role)
    headers = as_user("member")

    read = await api.get(f"{shop.admin}/settings", headers=headers)
    write = await api.patch(f"{shop.admin}/settings", json={"is_open": False}, headers=headers)

    assert read.status_code == 200
    assert write.status_code == (200 if may_change else 403)
    assert (await api.get(shop.public)).json()["rules"]["is_open"] is (not may_change)


# --- addresses --------------------------------------------------------------


async def test_a_customer_keeps_an_address_book(api: AsyncClient) -> None:
    me = as_user("asha")

    first = await api.post("/v1/me/addresses", json=HOME, headers=me)
    second = await api.post(
        "/v1/me/addresses", json=HOME | {"label": "Office", "line1": "4 GIDC"}, headers=me
    )

    assert (first.status_code, second.status_code) == (201, 201)
    # The first address becomes the default on its own.
    assert (first.json()["is_default"], second.json()["is_default"]) == (True, False)
    assert first.json()["label"] == "Home"

    switched = await api.patch(
        f"/v1/me/addresses/{second.json()['id']}",
        json={"is_default": True, "landmark": "Near bank"},
        headers=me,
    )
    listed = (await api.get("/v1/me/addresses", headers=me)).json()

    assert switched.json()["landmark"] == "Near bank"
    assert [(a["label"], a["is_default"]) for a in listed] == [("Office", True), ("Home", False)]

    deleted = await api.delete(f"/v1/me/addresses/{first.json()['id']}", headers=me)
    assert deleted.status_code == 204
    assert len((await api.get("/v1/me/addresses", headers=me)).json()) == 1


async def test_an_address_book_is_private(api: AsyncClient) -> None:
    mine = (await api.post("/v1/me/addresses", json=HOME, headers=as_user("asha"))).json()
    stranger = as_user("someone-else")

    assert (await api.get("/v1/me/addresses", headers=stranger)).json() == []
    assert (
        await api.patch(f"/v1/me/addresses/{mine['id']}", json={"city": "X"}, headers=stranger)
    ).status_code == 404
    assert (await api.delete(f"/v1/me/addresses/{mine['id']}", headers=stranger)).status_code == 404
    assert (await api.get("/v1/me/addresses")).status_code == 401
    assert len((await api.get("/v1/me/addresses", headers=as_user("asha"))).json()) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"pincode": "3880"},
        {"pincode": "ABCDEF"},
        {"phone": "12345"},
        {"phone": "call me"},
        {"recipient_name": "  "},
        {"line1": ""},
        {"city": None},
    ],
)
async def test_a_malformed_address_is_refused(api: AsyncClient, change: dict[str, Any]) -> None:
    response = await api.post("/v1/me/addresses", json=HOME | change, headers=as_user("asha"))

    assert response.status_code == 422


async def test_an_address_book_has_a_size_limit(api: AsyncClient) -> None:
    me = as_user("asha")
    for _ in range(20):
        assert (await api.post("/v1/me/addresses", json=HOME, headers=me)).status_code == 201

    response = await api.post("/v1/me/addresses", json=HOME, headers=me)

    assert response.status_code == 409
    assert response.json()["code"] == "address.too_many"
