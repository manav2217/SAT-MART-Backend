"""Catalogue: what customers can browse, what staff can change, and store isolation."""

from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.modules.catalogue.models import Category, Item, ItemSource
from app.modules.tenancy.permissions import Role
from tests.conftest import as_user
from tests.helpers import Shop, add_member, add_store, make_shop


async def add_item(session: AsyncSession, shop: Shop, name: str, **values: Any) -> Item:
    item = Item(
        tenant_id=shop.tenant_id,
        store_id=shop.store_id,
        name=name,
        **({"price_paise": 1000, "mrp_paise": 1000, "stock": 5} | values),
    )
    session.add(item)
    await session.flush()
    return item


async def add_category(session: AsyncSession, shop: Shop, name: str, **values: Any) -> Category:
    category = Category(tenant_id=shop.tenant_id, store_id=shop.store_id, name=name, **values)
    session.add(category)
    await session.flush()
    return category


def image_path(shop: Shop, name: str = "a.jpg") -> str:
    return f"{shop.tenant_id}/{shop.store_id}/{name}"


# --- customers --------------------------------------------------------------


async def test_customers_browse_without_signing_in(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    category = await add_category(db_session, shop, "Kirana", image_path=image_path(shop, "k.png"))
    item = await add_item(
        db_session,
        shop,
        "Tata Salt",
        category_id=category.id,
        price_paise=2700,
        mrp_paise=2800,
        unit="1 kg",
    )

    categories = await api.get(f"{shop.public}/categories")
    items = await api.get(f"{shop.public}/items")

    assert categories.status_code == 200
    assert categories.json() == [
        {
            "id": str(category.id),
            "name": "Kirana",
            "image_url": f"https://img.test/{image_path(shop, 'k.png')}",
            "sort_order": 0,
        }
    ]
    assert items.json() == {
        "items": [
            {
                "id": str(item.id),
                "name": "Tata Salt",
                "description": None,
                "category_id": str(category.id),
                "brand": None,
                "unit": "1 kg",
                "barcode": None,
                "mrp_paise": 2800,
                "price_paise": 2700,
                "in_stock": True,
                "low_stock_qty": "5.000",
                "is_featured": False,
                "image_url": None,
            }
        ],
        "next_cursor": None,
    }


async def test_customers_do_not_see_hidden_discontinued_or_unpriced_items(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await add_item(db_session, shop, "Visible")
    hidden = await add_item(db_session, shop, "Hidden", is_active=False)
    gone = await add_item(db_session, shop, "Gone", discontinued=True)
    free = await add_item(db_session, shop, "No price yet", price_paise=0, mrp_paise=0)
    await add_category(db_session, shop, "Hidden category", is_active=False)

    listing = await api.get(f"{shop.public}/items")

    assert [item["name"] for item in listing.json()["items"]] == ["Visible"]
    assert (await api.get(f"{shop.public}/items/{hidden.id}")).status_code == 404
    assert (await api.get(f"{shop.public}/items/{gone.id}")).status_code == 404
    assert (await api.get(f"{shop.public}/items/{free.id}")).status_code == 404
    assert (await api.get(f"{shop.public}/items/count")).json() == {"count": 1}
    assert (await api.get(f"{shop.public}/categories")).json() == []


async def test_an_item_with_no_stock_is_listed_as_out_of_stock(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    item = await add_item(db_session, shop, "Sold out", stock=0)

    response = await api.get(f"{shop.public}/items/{item.id}")

    assert response.json()["in_stock"] is False
    assert "stock" not in response.json()


async def test_items_come_in_pages(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    for name in ["Atta", "Besan", "Besan", "Chana", "Dal"]:
        await add_item(db_session, shop, name)

    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params = {"limit": "2"} | ({"cursor": cursor} if cursor else {})
        body = (await api.get(f"{shop.public}/items", params=params)).json()
        seen += [item["name"] for item in body["items"]]
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert seen == ["Atta", "Besan", "Besan", "Chana", "Dal"]
    assert pages == 3


async def pages_of(api: AsyncClient, url: str, **params: str) -> list[list[str]]:
    """Item names page by page, following the cursor to the end."""
    pages: list[list[str]] = []
    cursor: str | None = None
    while True:
        body = (await api.get(url, params=params | ({"cursor": cursor} if cursor else {}))).json()
        pages.append([item["name"] for item in body["items"]])
        cursor = body["next_cursor"]
        if cursor is None:
            return pages


async def test_items_sort_by_price_across_pages(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    for name, price in [
        ("Dal", 9000),
        ("Atta", 4000),
        ("Chana", 9000),
        ("Besan", 4000),
        ("Ghee", 60000),
    ]:
        await add_item(db_session, shop, name, price_paise=price, mrp_paise=price)
    url = f"{shop.public}/items"

    cheapest = await pages_of(api, url, sort="price_asc", limit="2")
    dearest = await pages_of(api, url, sort="price_desc", limit="2")

    # Equal prices come by name in both directions, and no row is lost or
    # repeated where a page ends between two items of the same price.
    assert cheapest == [["Atta", "Besan"], ["Chana", "Dal"], ["Ghee"]]
    assert dearest == [["Ghee", "Chana"], ["Dal", "Atta"], ["Besan"]]


async def test_a_cursor_from_another_sort_order_is_refused(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    for name in ["Atta", "Besan", "Chana"]:
        await add_item(db_session, shop, name)
    url = f"{shop.public}/items"
    by_name = (await api.get(url, params={"limit": "1"})).json()["next_cursor"]
    by_price = (await api.get(url, params={"limit": "1", "sort": "price_asc"})).json()[
        "next_cursor"
    ]

    for params in [
        {"cursor": by_name, "sort": "price_desc"},
        {"cursor": by_price},
        {"sort": "cheapest"},
    ]:
        response = await api.get(url, params=params)
        assert response.status_code == 422, params


async def test_items_are_fetched_by_id_for_a_saved_cart(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-mart")
    salt = await add_item(db_session, shop, "Salt")
    sugar = await add_item(db_session, shop, "Sugar")
    await add_item(db_session, shop, "Tea")
    hidden = await add_item(db_session, shop, "Hidden", is_active=False)
    theirs = await add_item(db_session, other, "Theirs")
    url = f"{shop.public}/items"

    wanted = [str(i.id) for i in (sugar, salt, hidden, theirs)]
    found = await api.get(url, params={"ids": wanted})

    # What is no longer on sale, or belongs to another shop, is left out.
    assert [item["name"] for item in found.json()["items"]] == ["Salt", "Sugar"]
    assert (await api.get(url, params={"ids": ["not-an-id"]})).status_code == 422
    too_many = [str(salt.id)] * 101
    assert (await api.get(url, params={"ids": too_many})).status_code == 422


async def test_items_are_counted_with_the_same_filters_as_the_list(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-mart")
    kirana = await add_category(db_session, shop, "Kirana")
    await add_item(db_session, shop, "Tata Salt", category_id=kirana.id, is_featured=True)
    await add_item(db_session, shop, "Tata Tea", category_id=kirana.id)
    await add_item(db_session, shop, "Soap")
    await add_item(db_session, shop, "Hidden", is_active=False)
    await add_item(db_session, other, "Tata Salt")
    url = f"{shop.public}/items/count"

    async def count(**params: str) -> int:
        response = await api.get(url, params=params)
        assert response.status_code == 200
        return response.json()["count"]

    assert await count() == 3
    assert await count(category_id=str(kirana.id)) == 2
    assert await count(featured="true") == 1
    assert await count(q="tata") == 2
    assert await count(q="nothing like this") == 0
    assert (await api.get(f"{other.public}/items/count")).json() == {"count": 1}


@pytest.mark.parametrize(
    ("stock", "reserved", "shown"),
    [
        ("3", "0", "3.000"),
        ("10", "0", "10.000"),
        ("11", "0", None),
        ("12", "4", "8.000"),
        ("0", "0", None),
    ],
)
async def test_customers_are_told_how_many_are_left_only_when_few_are(
    api: AsyncClient, db_session: AsyncSession, stock: str, reserved: str, shown: str | None
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    item = await add_item(
        db_session, shop, "Ghee", stock=Decimal(stock), reserved=Decimal(reserved)
    )

    body = (await api.get(f"{shop.public}/items/{item.id}")).json()

    left = body["low_stock_qty"]
    assert (left and Decimal(left)) == (shown and Decimal(shown))
    assert body["in_stock"] is (stock != "0")


@pytest.mark.parametrize("cursor", ["nonsense", "W10", "WyJhIiwibm90LWEtdXVpZCJd"])
async def test_a_bad_cursor_is_refused(
    api: AsyncClient, db_session: AsyncSession, cursor: str
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.get(f"{shop.public}/items", params={"cursor": cursor})

    assert response.status_code == 422
    assert response.json()["code"] == "request.invalid_cursor"


async def test_search_matches_part_of_a_name_or_a_whole_barcode(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await add_item(db_session, shop, "Tata Salt", barcode="8901058000276")
    await add_item(db_session, shop, "Tata Tea")
    await add_item(db_session, shop, "100% Juice")
    await add_item(db_session, shop, "Fortune Oil")

    async def names(q: str) -> list[str]:
        body = (await api.get(f"{shop.public}/items", params={"q": q})).json()
        return [item["name"] for item in body["items"]]

    assert await names("tata") == ["Tata Salt", "Tata Tea"]
    assert await names("8901058000276") == ["Tata Salt"]
    assert await names("89010") == []
    # % and _ are ordinary characters, not wildcards.
    assert await names("%") == ["100% Juice"]
    assert await names("_") == []


async def test_items_filter_by_category_and_featured(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    oil = await add_category(db_session, shop, "Oil")
    await add_item(db_session, shop, "Fortune Oil", category_id=oil.id, is_featured=True)
    await add_item(db_session, shop, "Tata Salt")

    by_category = await api.get(f"{shop.public}/items", params={"category_id": str(oil.id)})
    featured = await api.get(f"{shop.public}/items", params={"featured": "true"})

    assert [i["name"] for i in by_category.json()["items"]] == ["Fortune Oil"]
    assert [i["name"] for i in featured.json()["items"]] == ["Fortune Oil"]


async def test_one_shop_never_shows_another_shops_catalogue(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    mine = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    theirs = await add_item(db_session, other, "Their item")
    await add_category(db_session, other, "Their category")

    assert (await api.get(f"{mine.public}/items")).json()["items"] == []
    assert (await api.get(f"{mine.public}/categories")).json() == []
    assert (await api.get(f"{mine.public}/items/{theirs.id}")).status_code == 404
    # Staff of one shop cannot reach the other's item through their own shop either.
    assert (
        await api.get(f"{mine.admin}/items/{theirs.id}", headers=as_user(mine.owner))
    ).status_code == 404
    assert (
        await api.patch(
            f"{mine.admin}/items/{theirs.id}",
            json={"is_active": False},
            headers=as_user(mine.owner),
        )
    ).status_code == 404
    assert (await api.get(f"{other.admin}/items", headers=as_user(mine.owner))).status_code == 404


async def test_two_outlets_of_one_business_have_separate_catalogues(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    main = await make_shop(db_session, "sat-mart")
    branch = await add_store(db_session, main, "sat-mart-branch")
    branch_item = await add_item(db_session, branch, "Branch only")
    branch_category = await add_category(db_session, branch, "Branch category")
    headers = as_user(main.owner)

    assert (await api.get(f"{main.public}/items")).json()["items"] == []
    assert (await api.get(f"{main.admin}/categories", headers=headers)).json() == []
    assert (
        await api.get(f"{main.admin}/items/{branch_item.id}", headers=headers)
    ).status_code == 404
    assert (
        await api.delete(f"{main.admin}/categories/{branch_category.id}", headers=headers)
    ).status_code == 404
    # The same owner does reach it through the branch.
    assert (
        await api.get(f"{branch.admin}/items/{branch_item.id}", headers=headers)
    ).status_code == 200


async def test_a_closed_or_unknown_shop_is_not_found(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    assert (await api.get(f"/v1/stores/{uuid7()}/items")).status_code == 404
    assert (await api.get("/v1/stores/not-an-id/items")).status_code == 422


# --- staff: items -----------------------------------------------------------


async def test_staff_add_an_item_by_hand(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.post(
        f"{shop.admin}/items",
        json={"name": "Homemade Pickle", "price_paise": 12000, "stock": "4.500"},
        headers=as_user(shop.owner),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["source"] == "manual"
    assert body["external_id"] is None
    # No MRP given: the MRP is the selling price.
    assert body["mrp_paise"] == 12000
    assert body["stock"] == "4.500"


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "price_paise": 100},
        {"name": "X"},
        {"name": "X", "price_paise": -1},
        {"name": "X", "price_paise": 10_000_000_000},
        {"name": "X", "price_paise": 10.5},
        {"name": "X", "price_paise": 100, "gst_rate": "101"},
    ],
)
async def test_a_malformed_item_is_refused(
    api: AsyncClient, db_session: AsyncSession, payload: dict[str, Any]
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.post(f"{shop.admin}/items", json=payload, headers=as_user(shop.owner))

    assert response.status_code == 422
    assert response.json()["code"] == "request.invalid"


async def test_staff_change_what_the_shop_owns_on_a_synced_item(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    category = await add_category(db_session, shop, "Kirana")
    item = await add_item(db_session, shop, "Tata Salt", source=ItemSource.SYNC, external_id="T1")

    response = await api.patch(
        f"{shop.admin}/items/{item.id}",
        json={
            "description": "Iodised",
            "category_id": str(category.id),
            "is_featured": True,
            "is_active": False,
            "image_path": image_path(shop),
        },
        headers=as_user(shop.owner),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["description"] == "Iodised"
    assert body["category_id"] == str(category.id)
    assert body["is_featured"] is True
    assert body["is_active"] is False
    assert body["image_url"] == f"https://img.test/{image_path(shop)}"


@pytest.mark.parametrize("field", ["name", "price_paise", "mrp_paise", "stock", "barcode"])
async def test_what_the_billing_software_owns_cannot_be_changed_on_a_synced_item(
    api: AsyncClient, db_session: AsyncSession, field: str
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    item = await add_item(db_session, shop, "Tata Salt", source=ItemSource.SYNC, external_id="T1")
    value: Any = "x" if field in ("name", "barcode") else 1

    response = await api.patch(
        f"{shop.admin}/items/{item.id}", json={field: value}, headers=as_user(shop.owner)
    )

    assert response.status_code == 409
    assert response.json()["code"] == "item.managed_by_sync"


async def test_a_manual_item_can_be_fully_edited(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    item = await add_item(db_session, shop, "Pickle", description="Old")

    response = await api.patch(
        f"{shop.admin}/items/{item.id}",
        json={"name": "Mango Pickle", "price_paise": 15000, "description": None},
        headers=as_user(shop.owner),
    )

    body = response.json()
    assert (body["name"], body["price_paise"], body["description"]) == ("Mango Pickle", 15000, None)
    # Fields that were not sent are untouched.
    assert body["mrp_paise"] == 1000


async def test_a_required_field_cannot_be_set_to_null(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    item = await add_item(db_session, shop, "Pickle")

    response = await api.patch(
        f"{shop.admin}/items/{item.id}", json={"name": None}, headers=as_user(shop.owner)
    )

    assert response.status_code == 422


async def test_an_item_cannot_use_another_shops_category_or_image(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    mine = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    their_category = await add_category(db_session, other, "Theirs")
    item = await add_item(db_session, mine, "Pickle")

    category = await api.patch(
        f"{mine.admin}/items/{item.id}",
        json={"category_id": str(their_category.id)},
        headers=as_user(mine.owner),
    )
    image = await api.patch(
        f"{mine.admin}/items/{item.id}",
        json={"image_path": image_path(other)},
        headers=as_user(mine.owner),
    )

    assert (category.status_code, category.json()["code"]) == (422, "category.unknown")
    assert (image.status_code, image.json()["code"]) == (422, "image.invalid_path")


@pytest.mark.parametrize("path", ["a.jpg", "../x.jpg", "{prefix}", "{prefix}a/b.jpg", "{prefix}.."])
async def test_a_made_up_image_path_is_refused(
    api: AsyncClient, db_session: AsyncSession, path: str
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    path = path.replace("{prefix}", f"{shop.tenant_id}/{shop.store_id}/")

    response = await api.post(
        f"{shop.admin}/categories",
        json={"name": "Kirana", "image_path": path},
        headers=as_user(shop.owner),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "image.invalid_path"


async def test_the_database_refuses_a_category_of_another_store(
    db_session: AsyncSession,
) -> None:
    mine = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    their_category = await add_category(db_session, other, "Theirs")

    with pytest.raises(IntegrityError):
        await add_item(db_session, mine, "Pickle", category_id=their_category.id)


async def test_staff_list_items_including_hidden_ones(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await add_item(db_session, shop, "Visible")
    await add_item(db_session, shop, "Hidden", is_active=False)
    await add_item(db_session, shop, "Gone", discontinued=True, source=ItemSource.SYNC)

    async def names(**params: str) -> list[str]:
        response = await api.get(f"{shop.admin}/items", params=params, headers=as_user(shop.owner))
        return [item["name"] for item in response.json()["items"]]

    assert await names() == ["Gone", "Hidden", "Visible"]
    assert await names(is_active="false") == ["Hidden"]
    assert await names(discontinued="true") == ["Gone"]
    assert await names(source="manual") == ["Hidden", "Visible"]


# --- staff: categories and banners -----------------------------------------


async def test_staff_manage_categories(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    headers = as_user(shop.owner)

    created = await api.post(
        f"{shop.admin}/categories", json={"name": "Kirana", "sort_order": 2}, headers=headers
    )
    category_id = created.json()["id"]
    updated = await api.patch(
        f"{shop.admin}/categories/{category_id}",
        json={"name": "Grocery", "is_active": False},
        headers=headers,
    )
    listed = await api.get(f"{shop.admin}/categories", headers=headers)

    assert created.status_code == 201
    assert updated.json()["name"] == "Grocery"
    assert [(c["name"], c["sort_order"], c["is_active"]) for c in listed.json()] == [
        ("Grocery", 2, False)
    ]


async def test_deleting_a_category_keeps_its_items(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    category = await add_category(db_session, shop, "Kirana")
    item = await add_item(db_session, shop, "Tata Salt", category_id=category.id)
    headers = as_user(shop.owner)
    await api.post(
        f"{shop.admin}/banners",
        json={"image_path": image_path(shop), "category_id": str(category.id)},
        headers=headers,
    )

    deleted = await api.delete(f"{shop.admin}/categories/{category.id}", headers=headers)
    again = await api.delete(f"{shop.admin}/categories/{category.id}", headers=headers)

    assert deleted.status_code == 204
    assert again.status_code == 404
    kept = await api.get(f"{shop.admin}/items/{item.id}", headers=headers)
    assert kept.json()["category_id"] is None
    banners = await api.get(f"{shop.admin}/banners", headers=headers)
    assert banners.json()[0]["category_id"] is None


async def test_staff_manage_banners_and_customers_see_active_ones(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    headers = as_user(shop.owner)

    first = await api.post(
        f"{shop.admin}/banners",
        json={"title": "Diwali", "image_path": image_path(shop, "d.jpg"), "sort_order": 2},
        headers=headers,
    )
    second = await api.post(
        f"{shop.admin}/banners",
        json={"image_path": image_path(shop, "s.jpg"), "sort_order": 1},
        headers=headers,
    )
    assert (first.status_code, second.status_code) == (201, 201)

    public = await api.get(f"{shop.public}/banners")
    assert [b["image_url"].rsplit("/", 1)[1] for b in public.json()] == ["s.jpg", "d.jpg"]

    await api.patch(
        f"{shop.admin}/banners/{first.json()['id']}", json={"is_active": False}, headers=headers
    )
    await api.delete(f"{shop.admin}/banners/{second.json()['id']}", headers=headers)

    assert (await api.get(f"{shop.public}/banners")).json() == []
    assert len((await api.get(f"{shop.admin}/banners", headers=headers)).json()) == 1


async def test_a_banner_needs_an_image(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")

    response = await api.post(
        f"{shop.admin}/banners", json={"title": "Diwali"}, headers=as_user(shop.owner)
    )

    assert response.status_code == 422


# --- roles ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "may_change"),
    [(Role.OWNER, True), (Role.MANAGER, True), (Role.STAFF, True), (Role.DELIVERY, False)],
)
async def test_who_may_change_the_catalogue(
    api: AsyncClient, db_session: AsyncSession, role: Role, may_change: bool
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await add_member(db_session, shop, "member", role)
    headers = as_user("member")

    read = await api.get(f"{shop.admin}/items", headers=headers)
    write = await api.post(f"{shop.admin}/categories", json={"name": "Kirana"}, headers=headers)

    assert read.status_code == 200
    assert write.status_code == (201 if may_change else 403)


async def test_the_staff_catalogue_needs_a_login(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")

    assert (await api.get(f"{shop.admin}/items")).status_code == 401
    assert (await api.get(f"{shop.admin}/items", headers=as_user("customer"))).status_code == 404
    assert (
        await api.post(f"{shop.admin}/items", json={"name": "X", "price_paise": 1})
    ).status_code == 401


# --- search and caching (B17) ------------------------------------------------


async def test_name_search_uses_the_trigram_index(owner_session: AsyncSession) -> None:
    # As the owner, who may ANALYZE. Proves the index fits the query the API
    # runs (store filter plus ILIKE on a varchar column). On test-sized data the
    # planner rightly prefers reading the table, so that choice is turned off.
    shop = await make_shop(owner_session, "sat-mart")
    await owner_session.execute(
        text(
            "INSERT INTO app.items (id, tenant_id, store_id, name, price_paise, mrp_paise) "
            "SELECT gen_random_uuid(), :tenant, :store, 'Item ' || n, 1000, 1000 "
            "FROM generate_series(1, 20000) AS n"
        ),
        {"tenant": shop.tenant_id, "store": shop.store_id},
    )
    await add_item(owner_session, shop, "Tata Salt")
    await owner_session.execute(text("ANALYZE app.items"))
    await owner_session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = "\n".join(
        await owner_session.scalars(
            text("EXPLAIN SELECT id FROM app.items WHERE store_id = :s AND name ILIKE :q"),
            {"s": shop.store_id, "q": "%salt%"},
        )
    )
    assert "ix_items_name_trgm" in plan


async def test_what_shoppers_browse_may_be_cached_briefly_and_admin_lists_not(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    item = await add_item(db_session, shop, "Tata Salt")

    for path in ("/categories", "/items", "/items/count", f"/items/{item.id}", "/banners"):
        response = await api.get(f"{shop.public}{path}")
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "public, max-age=30", path
    missing = await api.get(f"{shop.public}/items/{uuid7()}")
    assert "cache-control" not in missing.headers
    admin = await api.get(f"{shop.admin}/items", headers=as_user(shop.owner))
    assert "public" not in admin.headers.get("cache-control", "")
