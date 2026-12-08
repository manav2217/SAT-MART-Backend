"""Operator commands. Run from the api folder: `python -m app.cli --help`."""

import argparse
import asyncio

from app.core.db import get_engine, get_sessionmaker
from app.core.errors import AppError
from app.modules.tenancy import service as tenancy_service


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

    args = parser.parse_args()
    return asyncio.run(_create_tenant(args))


if __name__ == "__main__":
    raise SystemExit(main())
