"""Operator commands. Run from the api folder: `python -m app.cli --help`."""

import argparse
import asyncio
from uuid import UUID

import httpx

from app.core.config import get_settings
from app.core.db import get_engine, get_sessionmaker
from app.core.errors import AppError
from app.modules.legacy_import import importer as legacy_import
from app.modules.media.storage import get_media_storage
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


def _old_bucket() -> str | None:
    """The old images' bucket, in the same Supabase project as the new one."""
    root = get_settings().supabase_url
    return f"{root.rstrip('/')}/storage/v1/object/public/product-images/" if root else None


async def _import_legacy(args: argparse.Namespace) -> int:
    storage = None if args.dry_run or args.skip_images else get_media_storage()
    try:
        async with (
            httpx.AsyncClient(timeout=30, follow_redirects=False) as client,
            get_sessionmaker()() as session,
        ):

            async def fetch(url: str) -> bytes:
                return await legacy_import.http_fetch(client, url)

            try:
                report = await legacy_import.import_legacy(
                    session,
                    store_id=args.store_id,
                    source_schema=args.source_schema,
                    auth_schema=args.auth_schema,
                    fetch=None if args.skip_images else fetch,
                    storage=storage,
                    image_url_prefix=args.image_url_prefix or _old_bucket(),
                )
            except legacy_import.ImportRefused as exc:
                await session.rollback()
                print("Nothing was imported:")
                for problem in exc.problems:
                    print(f"  - {problem}")
                return 1
            if args.dry_run:
                await session.rollback()
            else:
                await session.commit()
    finally:
        await get_engine().dispose()

    print("Dry run: nothing was saved." if args.dry_run else "Imported and committed.")
    for line in report.lines():
        print(f"  {line}")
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

    legacy = commands.add_parser(
        "import-legacy", help="Copy SAT MART's data from the old Supabase tables into a store"
    )
    legacy.add_argument("--store-id", required=True, type=UUID, help="An empty store to fill")
    legacy.add_argument("--source-schema", default="public", help="Where the old tables are")
    legacy.add_argument("--auth-schema", default="auth", help="Where Supabase keeps its users")
    legacy.add_argument(
        "--dry-run",
        action="store_true",
        help="Do everything, check it, then roll back. Images are downloaded but not saved.",
    )
    legacy.add_argument("--skip-images", action="store_true", help="Do not copy images")
    legacy.add_argument(
        "--image-url-prefix",
        help="Download only images under this address. Default: the product-images "
        "bucket of SUPABASE_URL",
    )

    args = parser.parse_args()
    handlers = {
        "create-tenant": _create_tenant,
        "create-agent-key": _create_agent_key,
        "expire-orders": _expire_orders,
        "import-legacy": _import_legacy,
    }
    return asyncio.run(handlers[args.command](args))


if __name__ == "__main__":
    raise SystemExit(main())
