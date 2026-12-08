"""Operator commands. Run from the api folder: `python -m app.cli --help`."""

import argparse
import asyncio
from uuid import UUID

from app.core.db import get_engine, get_sessionmaker
from app.core.errors import AppError
from app.modules.orders import service as order_service
from app.modules.sync import service as sync_service
from app.modules.tenancy import repository as tenancy_repository
from app.modules.tenancy import service as tenancy_service
from app.modules.tenancy.context import PublicStore


async def _create_tenant(args: argparse.Namespace) -> int:
    try:
        async with get_sessionmaker()() as session:
            created = await tenancy_service.create_tenant_with_owner(
                session,
                name=args.name,
                slug=args.slug,
                owner_auth_subject=args.owner_subject,
                store_name=args.store_name,
                store_slug=args.store_slug,
            )
            await session.commit()
    except AppError as exc:
        print(f"Not created: {exc.title}. {exc.detail or ''}".strip())
        return 1
    finally:
        await get_engine().dispose()

    print(f"tenant_id      {created.tenant_id}")
    print(f"store_id       {created.store_id}")
    print(f"owner_user_id  {created.owner_user_id}")
    return 0


async def _create_agent_key(args: argparse.Namespace) -> int:
    try:
        async with get_sessionmaker()() as session:
            store = await tenancy_repository.get_active_store(session, store_id=args.store_id)
            if store is None:
                print("Not created: no active store with that id.")
                return 1
            scope = PublicStore(tenant_id=store.tenant_id, store_id=store.id)
            _, key = await sync_service.create_key(session, scope, name=args.name, created_by=None)
            await session.commit()
    except AppError as exc:
        print(f"Not created: {exc.title}. {exc.detail or ''}".strip())
        return 1
    finally:
        await get_engine().dispose()

    print("Put this key in the sync agent's config. It is not shown again.")
    print(key)
    return 0


async def _expire_orders(_: argparse.Namespace) -> int:
    try:
        async with get_sessionmaker()() as session:
            expired = await order_service.expire_unpaid_orders(session)
            await session.commit()
    finally:
        await get_engine().dispose()
    print(f"expired {expired}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser(
        "create-tenant", help="Onboard a business: tenant, first store and owner"
    )
    create.add_argument("--name", required=True, help='Business name, e.g. "SAT MART"')
    create.add_argument("--slug", required=True, help="Short unique name, e.g. sat-mart")
    create.add_argument(
        "--owner-subject",
        required=True,
        help="The owner's user id in the identity provider (Supabase > Authentication > Users)",
    )
    create.add_argument("--store-name", help="Defaults to the business name")
    create.add_argument("--store-slug", help="Defaults to the business slug")

    agent_key = commands.add_parser(
        "create-agent-key", help="Create a key for a store's sync agent"
    )
    agent_key.add_argument("--store-id", required=True, type=UUID)
    agent_key.add_argument("--name", required=True, help='What the key is for, e.g. "Shop PC"')

    commands.add_parser("expire-orders", help="Cancel online orders that were not paid in time")

    args = parser.parse_args()
    handlers = {
        "create-tenant": _create_tenant,
        "create-agent-key": _create_agent_key,
        "expire-orders": _expire_orders,
    }
    return asyncio.run(handlers[args.command](args))


if __name__ == "__main__":
    raise SystemExit(main())
