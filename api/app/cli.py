"""Operator commands. Run from the api folder: `python -m app.cli --help`."""

import argparse
import asyncio

from app.core.db import get_engine, get_sessionmaker
from app.core.errors import AppError
from app.modules.orders import service as order_service
from app.modules.shop import rules
from app.modules.shop import service as shop_service
from app.modules.sync import service as sync_service


async def _setup_shop(args: argparse.Namespace) -> int:
    try:
        async with get_sessionmaker()() as session:
            if args.name:
                await rules.update_rules(session, {"name": args.name.strip()})
            owner_id = await shop_service.make_owner(session, auth_subject=args.owner_subject)
            shop = await rules.get_rules(session)
            await session.commit()
    finally:
        await get_engine().dispose()

    print(f"shop_name      {shop.name}")
    print(f"owner_user_id  {owner_id}")
    return 0


async def _create_agent_key(args: argparse.Namespace) -> int:
    try:
        async with get_sessionmaker()() as session:
            _, key = await sync_service.create_key(session, name=args.name, created_by=None)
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

    setup = commands.add_parser(
        "setup-shop", help="Name the shop and make someone its owner. Safe to run again."
    )
    setup.add_argument(
        "--owner-subject",
        required=True,
        help="The owner's user id in the identity provider (Supabase > Authentication > Users)",
    )
    setup.add_argument(
        "--name", help='The shop\'s name, e.g. "SAT MART". Left as it is if not given'
    )

    agent_key = commands.add_parser("create-agent-key", help="Create a key for the sync agent")
    agent_key.add_argument("--name", required=True, help='What the key is for, e.g. "Shop PC"')

    commands.add_parser("expire-orders", help="Cancel online orders that were not paid in time")

    args = parser.parse_args()
    handlers = {
        "setup-shop": _setup_shop,
        "create-agent-key": _create_agent_key,
        "expire-orders": _expire_orders,
    }
    return asyncio.run(handlers[args.command](args))


if __name__ == "__main__":
    raise SystemExit(main())
