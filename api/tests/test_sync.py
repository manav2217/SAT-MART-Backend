"""The sync agent's API: its keys, a sync run from start to finish, and store isolation."""

from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.modules.catalogue.models import Category, Item
from app.modules.sync import keys
from app.modules.sync.models import AgentKey
from app.modules.tenancy.models import Store
from app.modules.tenancy.permissions import Role
from tests.conftest import as_user
from tests.helpers import Shop, add_member, add_store, as_agent, make_agent_key, make_shop

SALT = {"external_id": "T1", "name": "Tata Salt", "price_paise": 2700, "mrp_paise": 2800}
OIL = {"external_id": "T2", "name": "Fortune Oil", "price_paise": 14900, "mrp_paise": 17500}


class Agent:
    """A sync agent talking to the API with one key."""

    def __init__(self, api: AsyncClient, key: str) -> None:
        self.api = api
        self.headers = as_agent(key)

    async def start(self) -> str:
        response = await self.api.post("/v1/agent/sync-runs", headers=self.headers)
        assert response.status_code == 201, response.text
        return response.json()["id"]

    async def send(self, run_id: str, *items: dict[str, Any]) -> dict[str, Any]:
        response = await self.api.post(
            f"/v1/agent/sync-runs/{run_id}/items", json={"items": items}, headers=self.headers
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def complete(self, run_id: str, **body: Any) -> dict[str, Any]:
        response = await self.api.post(
            f"/v1/agent/sync-runs/{run_id}/complete", json=body, headers=self.headers
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def sync(self, *items: dict[str, Any], **complete: Any) -> dict[str, Any]:
        run_id = await self.start()
        if items:
            await self.send(run_id, *items)
        return await self.complete(run_id, **complete)


async def agent_for(api: AsyncClient, session: AsyncSession, shop: Shop) -> Agent:
    return Agent(api, await make_agent_key(session, shop))


async def items_of(session: AsyncSession, shop: Shop) -> dict[str, Item]:
    rows = await session.scalars(select(Item).where(Item.store_id == shop.store_id))
    found = {item.external_id or item.name: item for item in rows}
    for item in found.values():
        await session.refresh(item)
    return found


# --- keys -------------------------------------------------------------------


def test_a_key_is_random_and_only_its_hash_is_kept() -> None:
    first, second = keys.generate(), keys.generate()

    assert first.key != second.key
    assert keys.prefix_of(first.key) == first.prefix
    assert first.key_hash not in first.key
    assert keys.matches(first.key, first.key_hash)
    assert not keys.matches(second.key, first.key_hash)


@pytest.mark.parametrize(
    "text",
    ["", "sm_agent_", "sm_agent_abc_def", "SM_AGENT_" + "a" * 12 + "_" + "b" * 64, "x" * 86],
)
def test_text_that_is_not_shaped_like_a_key_has_no_prefix(text: str) -> None:
    assert keys.prefix_of(text) is None


async def test_a_key_identifies_its_store(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    key = await make_agent_key(db_session, shop)

    response = await api.get("/v1/agent/whoami", headers=as_agent(key))

    assert response.status_code == 200
    assert response.json() == {
        "tenant_id": str(shop.tenant_id),
        "store_id": str(shop.store_id),
        "store_name": "Sat-Mart",
    }
    stored = await db_session.scalar(select(AgentKey))
    assert stored is not None
    assert key not in (stored.key_hash, stored.prefix)
    assert stored.last_used_at is not None


async def test_a_wrong_or_missing_key_is_refused(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    key = await make_agent_key(db_session, shop)
    right_prefix_wrong_secret = key[:-1] + ("0" if key[-1] != "0" else "1")

    for headers in (
        {},
        as_agent("not-a-key"),
        as_agent(keys.generate().key),
        as_agent(right_prefix_wrong_secret),
        # A staff login is not an agent key.
        as_user(shop.owner),
    ):
        response = await api.post("/v1/agent/sync-runs", headers=headers)
        assert response.status_code == 401
        assert response.json()["code"] == "auth.invalid_agent_key"


async def test_an_agent_key_is_not_a_staff_login(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    key = await make_agent_key(db_session, shop)

    response = await api.get(f"{shop.admin}/items", headers=as_agent(key))

    assert response.status_code == 404


async def test_a_key_stops_working_when_revoked_or_when_the_store_is_closed(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    closed = await make_shop(db_session, "closed-shop")
    revoked_key = await make_agent_key(db_session, shop)
    closed_key = await make_agent_key(db_session, closed)
    await db_session.execute(
        update(AgentKey)
        .where(AgentKey.store_id == shop.store_id)
        .values(revoked_at=datetime.now(UTC))
    )
    await db_session.execute(
        update(Store).where(Store.id == closed.store_id).values(is_active=False)
    )

    assert (await api.get("/v1/agent/whoami", headers=as_agent(revoked_key))).status_code == 401
    assert (await api.get("/v1/agent/whoami", headers=as_agent(closed_key))).status_code == 401


async def test_an_owner_creates_lists_and_revokes_keys(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    headers = as_user(shop.owner)

    created = await api.post(f"{shop.admin}/agent-keys", json={"name": "Shop PC"}, headers=headers)
    key = created.json()["key"]
    listed = await api.get(f"{shop.admin}/agent-keys", headers=headers)

    assert created.status_code == 201
    assert key.startswith(f"sm_agent_{created.json()['prefix']}_")
    assert (await api.get("/v1/agent/whoami", headers=as_agent(key))).status_code == 200
    # The list never contains the key or its hash.
    assert [set(row) for row in listed.json()] == [
        {"id", "name", "prefix", "created_at", "last_used_at", "revoked_at"}
    ]

    revoked = await api.delete(f"{shop.admin}/agent-keys/{created.json()['id']}", headers=headers)

    assert revoked.status_code == 204
    assert (await api.get("/v1/agent/whoami", headers=as_agent(key))).status_code == 401
    after = await api.get(f"{shop.admin}/agent-keys", headers=headers)
    assert after.json()[0]["revoked_at"] is not None


async def test_a_store_has_a_limited_number_of_working_keys(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    headers = as_user(shop.owner)
    for number in range(5):
        await api.post(f"{shop.admin}/agent-keys", json={"name": f"PC {number}"}, headers=headers)

    response = await api.post(f"{shop.admin}/agent-keys", json={"name": "PC 6"}, headers=headers)

    assert response.status_code == 409
    assert response.json()["code"] == "agent_key.too_many"


@pytest.mark.parametrize("role", [Role.MANAGER, Role.STAFF, Role.DELIVERY])
async def test_only_an_owner_manages_keys(
    api: AsyncClient, db_session: AsyncSession, role: Role
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    await add_member(db_session, shop, "member", role)
    headers = as_user("member")

    assert (await api.get(f"{shop.admin}/agent-keys", headers=headers)).status_code == 403
    assert (
        await api.post(f"{shop.admin}/agent-keys", json={"name": "x"}, headers=headers)
    ).status_code == 403


async def test_an_owner_cannot_touch_another_shops_keys(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    mine = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    their_key = await make_agent_key(db_session, other)
    stored = await db_session.scalar(select(AgentKey).where(AgentKey.store_id == other.store_id))
    assert stored is not None

    response = await api.delete(f"{mine.admin}/agent-keys/{stored.id}", headers=as_user(mine.owner))

    assert response.status_code == 404
    assert (await api.get("/v1/agent/whoami", headers=as_agent(their_key))).status_code == 200


# --- a sync run -------------------------------------------------------------


async def test_a_sync_creates_items_and_their_categories(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)

    run = await agent.sync(
        SALT | {"category": "Kirana", "stock": "110", "barcode": "8901058000276", "gst_rate": "5"},
        OIL | {"category": "Kirana", "stock": "0"},
        message="2 new",
    )

    assert run["status"] == "ok"
    assert (run["items_upserted"], run["items_created"], run["items_discontinued"]) == (2, 2, 0)
    assert run["message"] == "2 new"
    assert run["finished_at"] is not None

    listing = (await api.get(f"{shop.public}/items")).json()["items"]
    categories = (await api.get(f"{shop.public}/categories")).json()
    assert [(i["name"], i["price_paise"], i["in_stock"]) for i in listing] == [
        ("Fortune Oil", 14900, False),
        ("Tata Salt", 2700, True),
    ]
    assert [c["name"] for c in categories] == ["Kirana"]
    assert {i["category_id"] for i in listing} == {categories[0]["id"]}
    salt = (await items_of(db_session, shop))["T1"]
    assert (salt.source, salt.barcode, str(salt.gst_rate)) == ("sync", "8901058000276", "5.00")


async def test_a_second_sync_updates_prices_and_keeps_what_the_shop_set(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    await agent.sync(SALT | {"category": "Kirana"})
    salt = (await items_of(db_session, shop))["T1"]
    staples = Category(tenant_id=shop.tenant_id, store_id=shop.store_id, name="Staples")
    db_session.add(staples)
    await db_session.flush()
    image = f"{shop.tenant_id}/{shop.store_id}/salt.jpg"
    patched = await api.patch(
        f"{shop.admin}/items/{salt.id}",
        json={
            "description": "Iodised",
            "image_path": image,
            "is_featured": True,
            "is_active": False,
            "category_id": str(staples.id),
        },
        headers=as_user(shop.owner),
    )
    assert patched.status_code == 200
    # The owner renames the category the sync created.
    await db_session.execute(
        update(Category).where(Category.external_id == "Kirana").values(name="Grocery")
    )

    run = await agent.sync(
        SALT | {"name": "Tata Salt 1kg", "price_paise": 2900, "category": "Kirana"}
    )

    assert (run["items_upserted"], run["items_created"]) == (1, 0)
    salt = (await items_of(db_session, shop))["T1"]
    assert (salt.name, salt.price_paise) == ("Tata Salt 1kg", 2900)
    assert (salt.description, salt.image_path, salt.is_featured, salt.is_active) == (
        "Iodised",
        image,
        True,
        False,
    )
    # Re-categorised by the shop: the sync does not move it back.
    assert salt.category_id == staples.id
    names = await db_session.scalars(select(Category.name).order_by(Category.name))
    assert list(names) == ["Grocery", "Staples"]


async def test_a_field_the_source_does_not_have_is_left_alone(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    await agent.sync(SALT | {"stock": "40", "brand": "Tata"})

    # A source with prices only: no stock, no brand.
    await agent.sync({"external_id": "T1", "name": "Tata Salt", "price_paise": 3000})

    salt = (await items_of(db_session, shop))["T1"]
    assert (salt.price_paise, str(salt.stock), salt.brand) == (3000, "40.000", "Tata")
    assert salt.mrp_paise == 2800


async def test_a_missing_mrp_becomes_the_selling_price(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)

    await agent.sync(
        {"external_id": "A", "name": "A", "price_paise": 500, "mrp_paise": 0},
        {"external_id": "B", "name": "B", "price_paise": 700, "mrp_paise": None},
    )

    items = await items_of(db_session, shop)
    assert (items["A"].mrp_paise, items["B"].mrp_paise) == (500, 700)


async def test_items_the_run_did_not_send_are_hidden_and_come_back_later(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    await agent.sync(SALT, OIL)
    manual = await api.post(
        f"{shop.admin}/items",
        json={"name": "Homemade Pickle", "price_paise": 12000},
        headers=as_user(shop.owner),
    )
    assert manual.status_code == 201

    run = await agent.sync(SALT)

    assert run["items_discontinued"] == 1
    items = await items_of(db_session, shop)
    assert (items["T1"].discontinued, items["T2"].discontinued) == (False, True)
    # Items added by hand are never hidden by a sync.
    assert items["Homemade Pickle"].discontinued is False
    listing = (await api.get(f"{shop.public}/items")).json()["items"]
    assert [i["name"] for i in listing] == ["Homemade Pickle", "Tata Salt"]

    back = await agent.sync(SALT, OIL)

    assert (back["items_created"], back["items_discontinued"]) == (0, 0)
    assert (await items_of(db_session, shop))["T2"].discontinued is False


async def test_an_empty_run_hides_nothing(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    await agent.sync(SALT)

    run = await agent.sync()

    assert (run["status"], run["items_discontinued"]) == ("ok", 0)
    assert (await items_of(db_session, shop))["T1"].discontinued is False


def stock(count: int) -> list[dict[str, Any]]:
    return [
        {"external_id": f"S{n}", "name": f"Item {n}", "price_paise": 1000} for n in range(count)
    ]


async def test_a_run_that_missed_most_of_the_catalogue_hides_nothing(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    """A half-read export must not empty the shop."""
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    everything = stock(100)
    await agent.sync(*everything)

    partial = await agent.sync(*everything[:40], message="read 40 rows")

    assert (partial["status"], partial["items_discontinued"]) == ("ok", 0)
    assert partial["message"].startswith("60 items were not in this run and were left on sale")
    assert partial["message"].endswith("read 40 rows")
    assert not any(item.discontinued for item in (await items_of(db_session, shop)).values())

    # Half missing is still believable: those are hidden.
    run = await agent.sync(*everything[:50])
    assert (run["items_discontinued"], run["message"]) == (50, None)


async def test_a_small_shop_can_lose_many_of_its_few_items(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    everything = stock(30)
    await agent.sync(*everything)

    run = await agent.sync(*everything[:5])

    assert run["items_discontinued"] == 25


async def test_hiding_missing_items_can_be_switched_off(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    await agent.sync(SALT, OIL)

    run = await agent.sync(SALT, discontinue_missing=False)

    assert run["items_discontinued"] == 0
    assert (await items_of(db_session, shop))["T2"].discontinued is False


async def test_a_large_sync_is_sent_in_batches(api: AsyncClient, db_session: AsyncSession) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    rows = [
        {"external_id": f"C{n:04d}", "name": f"Item {n:04d}", "price_paise": 100 + n}
        for n in range(1500)
    ]

    run_id = await agent.start()
    first = await agent.send(run_id, *rows[:1000])
    # The same batch again, as after a network error: nothing is doubled.
    again = await agent.send(run_id, *rows[:1000])
    second = await agent.send(run_id, *rows[1000:])
    run = await agent.complete(run_id)

    assert (first["created"], again["created"], second["created"]) == (1000, 0, 500)
    assert run["items_created"] == 1500
    assert run["items_discontinued"] == 0
    assert len(await items_of(db_session, shop)) == 1500


async def test_the_last_row_wins_when_a_code_repeats_in_a_batch(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)

    run_id = await agent.start()
    result = await agent.send(run_id, SALT, SALT | {"price_paise": 3100})

    assert result == {"upserted": 1, "created": 1}
    assert (await items_of(db_session, shop))["T1"].price_paise == 3100


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"external_id": "", "name": "X"}],
        [{"external_id": "A"}],
        [{"external_id": "A", "name": "X", "price_paise": -5}],
        [{"external_id": "A", "name": "X", "price_paise": 10_000_000_000}],
        [{"external_id": "A", "name": "X", "stock": "1e12"}],
        [{"external_id": "A", "name": "X", "price_paise": "12.50"}],
        [{"external_id": f"A{n}", "name": "X"} for n in range(1001)],
    ],
)
async def test_a_malformed_batch_is_refused_whole(
    api: AsyncClient, db_session: AsyncSession, items: list[dict[str, Any]]
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    run_id = await agent.start()

    # A good row next to the bad one: nothing of the batch is stored.
    response = await api.post(
        f"/v1/agent/sync-runs/{run_id}/items",
        json={"items": [SALT, *items] if items else []},
        headers=agent.headers,
    )

    assert response.status_code == 422
    assert await items_of(db_session, shop) == {}


async def test_a_run_that_has_ended_takes_no_more_items(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    run_id = await agent.start()
    await agent.complete(run_id)

    for path, body in (
        ("items", {"items": [SALT]}),
        ("complete", {}),
        ("fail", {"message": "late"}),
    ):
        response = await api.post(
            f"/v1/agent/sync-runs/{run_id}/{path}", json=body, headers=agent.headers
        )
        assert response.status_code == 409
        assert response.json()["code"] == "sync_run.not_running"


async def test_a_failed_run_is_recorded_and_hides_nothing(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    await agent.sync(SALT, OIL)

    run_id = await agent.start()
    await agent.send(run_id, SALT)
    failed = await api.post(
        f"/v1/agent/sync-runs/{run_id}/fail",
        json={"message": "Could not read the billing database. " + "x" * 900},
        headers=agent.headers,
    )

    assert failed.status_code == 200
    assert failed.json()["status"] == "error"
    assert len(failed.json()["message"]) == 500
    assert (await items_of(db_session, shop))["T2"].discontinued is False


async def test_starting_a_run_closes_one_left_open(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    abandoned = await agent.start()

    await agent.sync(SALT)

    runs = (await api.get(f"{shop.admin}/sync-runs", headers=as_user(shop.owner))).json()
    by_id = {run["id"]: run for run in runs}
    assert by_id[abandoned]["status"] == "error"
    assert by_id[abandoned]["message"].startswith("Abandoned")
    assert sorted(run["status"] for run in runs) == ["error", "ok"]


# --- isolation --------------------------------------------------------------


async def test_one_stores_sync_never_touches_another_store(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    mine = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    my_agent = await agent_for(api, db_session, mine)
    their_agent = await agent_for(api, db_session, other)
    # Both shops use the same item code and the same category name.
    await their_agent.sync(SALT | {"category": "Kirana", "price_paise": 9900}, OIL)

    run = await my_agent.sync(SALT | {"category": "Kirana"})

    assert (run["items_created"], run["items_discontinued"]) == (1, 0)
    theirs = await items_of(db_session, other)
    assert theirs["T1"].price_paise == 9900
    assert theirs["T2"].discontinued is False
    assert len(list(await db_session.scalars(select(Category)))) == 2
    assert (await items_of(db_session, mine))["T1"].price_paise == 2700


async def test_an_agent_cannot_use_another_stores_run(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    mine = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    my_agent = await agent_for(api, db_session, mine)
    their_agent = await agent_for(api, db_session, other)
    their_run = await their_agent.start()

    for path, body in (("items", {"items": [SALT]}), ("complete", {}), ("fail", {"message": "x"})):
        response = await api.post(
            f"/v1/agent/sync-runs/{their_run}/{path}", json=body, headers=my_agent.headers
        )
        assert response.status_code == 404
        assert response.json()["code"] == "sync_run.not_found"
    assert (
        await api.post(f"/v1/agent/sync-runs/{uuid7()}/complete", json={}, headers=my_agent.headers)
    ).status_code == 404
    assert await items_of(db_session, other) == {}


async def test_two_outlets_of_one_business_sync_separately(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    main = await make_shop(db_session, "sat-mart")
    branch = await add_store(db_session, main, "sat-mart-branch")
    main_agent = await agent_for(api, db_session, main)
    branch_agent = await agent_for(api, db_session, branch)
    await branch_agent.sync(SALT | {"price_paise": 9900}, OIL)
    branch_run = await branch_agent.start()

    run = await main_agent.sync(SALT)

    # The branch's items are not hidden, and its open run is not closed or usable.
    assert run["items_discontinued"] == 0
    assert (await items_of(db_session, branch))["T2"].discontinued is False
    assert (await items_of(db_session, branch))["T1"].price_paise == 9900
    stolen = await api.post(
        f"/v1/agent/sync-runs/{branch_run}/items",
        json={"items": [SALT]},
        headers=main_agent.headers,
    )
    assert stolen.status_code == 404
    assert (await branch_agent.complete(branch_run))["status"] == "ok"
    history = await api.get(f"{main.admin}/sync-runs", headers=as_user(main.owner))
    assert len(history.json()) == 1


# --- run history ------------------------------------------------------------


async def test_staff_see_their_own_stores_run_history(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    mine = await make_shop(db_session, "sat-mart")
    other = await make_shop(db_session, "other-shop")
    await (await agent_for(api, db_session, mine)).sync(SALT)
    await (await agent_for(api, db_session, other)).sync(SALT, OIL)
    await add_member(db_session, mine, "staff", Role.STAFF)
    await add_member(db_session, mine, "rider", Role.DELIVERY)

    history = await api.get(f"{mine.admin}/sync-runs", headers=as_user("staff"))

    assert history.status_code == 200
    assert [(run["status"], run["items_upserted"]) for run in history.json()] == [("ok", 1)]
    assert (await api.get(f"{mine.admin}/sync-runs", headers=as_user("rider"))).status_code == 403
    assert (await api.get(f"{mine.admin}/sync-runs")).status_code == 401


# --- mass repricing (B16) ---------------------------------------------------


async def test_a_batch_that_reprices_most_items_wildly_is_refused(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    """A wrong column mapping or a leaked key must not reprice the whole shop."""
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    everything = stock(100)
    await agent.sync(*everything)
    run_id = await agent.start()

    cheap = [item | {"price_paise": 100} for item in everything]
    refused = await api.post(
        f"/v1/agent/sync-runs/{run_id}/items", json={"items": cheap}, headers=agent.headers
    )

    assert refused.status_code == 409
    assert refused.json()["code"] == "sync.mass_repricing"
    assert (refused.json()["repriced"], refused.json()["known"]) == (100, 100)
    prices = {item.price_paise for item in (await items_of(db_session, shop)).values()}
    assert prices == {1000}


async def test_ordinary_price_changes_go_through(
    api: AsyncClient, db_session: AsyncSession
) -> None:
    shop = await make_shop(db_session, "sat-mart")
    agent = await agent_for(api, db_session, shop)
    everything = stock(100)
    await agent.sync(*everything)

    # Every price up 18% (a GST change), or a few prices halved: both believable.
    await agent.sync(*[item | {"price_paise": 1180} for item in everything])
    few = [item | {"price_paise": 400} if n < 20 else item for n, item in enumerate(everything)]
    await agent.sync(*few)
    # New items have no old price to compare with.
    await agent.sync(
        *stock(100),
        *[{"external_id": f"N{n}", "name": f"New {n}", "price_paise": 99} for n in range(100)],
    )

    items = await items_of(db_session, shop)
    assert items["S0"].price_paise == 1000
    assert items["N0"].price_paise == 99
