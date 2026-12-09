"""Copies SAT MART's data from the old Supabase tables into a store of the new system.

The old system kept its data in the `public` schema of the same database, and
its users in Supabase's `auth.users`. This reads those tables and writes the
new ones in the caller's transaction; it never writes to the old tables.

* Every row gets a new time-ordered id made from its `created_at`, because the
  API sorts lists by id. Links between rows follow the new ids.
* Users keep their Supabase login: the new user's `auth_subject` is the old id.
* Money becomes paise. Statuses keep their names; item source "turnover" is "sync".
* Images are copied from their old URLs into the new image storage.
* Order lines whose item was deleted point to a hidden "discontinued" item
  with the line's name, because order lines must name an item.
* Not copied: sync runs and app error reports (history only), and device
  tokens of the old Flutter dashboard (that app is retired).

It refuses a store that already has a catalogue or orders, refuses data that
will not fit, and compares counts and money totals before returning. Any
problem raises `ImportRefused`; the caller rolls back.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SCHEMA
from app.core.errors import AppError
from app.modules.media.images import detect_image_type, new_image_path
from app.modules.media.storage import MediaStorage, StorageError
from app.modules.tenancy import repository as tenancy_repository
from app.modules.tenancy.context import PublicStore

Fetch = Callable[[str], Awaitable[bytes]]

MAX_FETCHED_IMAGE_BYTES = 10 * 1024 * 1024
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

# Tables the import reads, in the old schema.
SOURCE_TABLES = (
    "profiles",
    "store_settings",
    "categories",
    "items",
    "banners",
    "addresses",
    "orders",
    "order_items",
    "payments",
    "staff_notifications",
    "device_tokens",
)

# Old text columns that are unlimited, and the length the new column allows.
# `m_user` is the import's own list of users (old profile, else Supabase user).
_LENGTH_LIMITS = (
    ("m_user", "phone", 32),
    ("m_user", "email", 320),
    ("m_user", "full_name", 200),
    ("{src}.store_settings", "store_name", 200),
    ("{src}.store_settings", "phone", 32),
    ("{src}.store_settings", "address", 500),
    ("{src}.categories", "name", 200),
    ("{src}.categories", "external_id", 200),
    ("{src}.items", "name", 300),
    ("{src}.items", "external_id", 100),
    ("{src}.items", "barcode", 64),
    ("{src}.items", "brand", 200),
    ("{src}.items", "unit", 50),
    ("{src}.banners", "title", 200),
    ("{src}.addresses", "label", 50),
    ("{src}.addresses", "recipient_name", 200),
    ("{src}.addresses", "phone", 32),
    ("{src}.addresses", "line1", 300),
    ("{src}.addresses", "line2", 300),
    ("{src}.addresses", "landmark", 200),
    ("{src}.addresses", "city", 100),
    ("{src}.addresses", "state", 100),
    ("{src}.addresses", "pincode", 10),
    ("{src}.orders", "customer_name", 200),
    ("{src}.orders", "customer_phone", 32),
    ("{src}.orders", "notes", 500),
    ("{src}.order_items", "name", 300),
    ("{src}.order_items", "unit", 50),
    ("{src}.payments", "provider", 20),
    ("{src}.payments", "provider_order_id", 64),
    ("{src}.payments", "provider_payment_id", 64),
    ("{src}.staff_notifications", "title", 200),
    ("{src}.staff_notifications", "body", 300),
    ("{src}.device_tokens", "token", 512),
    ("{src}.device_tokens", "platform", 40),
)


class ImportRefused(Exception):
    """The import cannot go ahead, or its result did not check out."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class ImportReport:
    imported: dict[str, int] = field(default_factory=dict[str, int])
    # What was left out on purpose, and how many.
    skipped: dict[str, int] = field(default_factory=dict[str, int])
    images_found: int = 0
    images_copied: int = 0
    image_failures: list[str] = field(default_factory=list[str])
    # Old owner, staff and delivery profiles that become members of the store.
    # Read this list in the dry run: anyone who should no longer have access
    # must be changed in the old dashboard first.
    staff: list[str] = field(default_factory=list[str])

    def lines(self) -> list[str]:
        out = [f"{name:<28}{count:>8}" for name, count in self.imported.items()]
        out += [f"member: {person}" for person in self.staff]
        out += [
            f"skipped: {reason:<19}{count:>8}" for reason, count in self.skipped.items() if count
        ]
        out.append(f"{'images found':<28}{self.images_found:>8}")
        out.append(f"{'images copied':<28}{self.images_copied:>8}")
        out += [f"image not copied: {failure}" for failure in self.image_failures]
        return out


async def import_legacy(
    session: AsyncSession,
    *,
    store_id: UUID,
    source_schema: str = "public",
    auth_schema: str = "auth",
    fetch: Fetch | None = None,
    storage: MediaStorage | None = None,
    image_url_prefix: str | None = None,
) -> ImportReport:
    """Imports everything into the store. Without `fetch`, images are not copied.

    With `fetch` but no `storage` (a dry run), images are downloaded and checked
    but not saved. Only images whose address starts with `image_url_prefix`
    (the old bucket, e.g. https://REF.supabase.co/storage/v1/object/public/product-images/)
    are downloaded: the addresses come from the database, and the import runs
    inside the cloud, where an arbitrary address could reach internal services.
    """
    for name in (source_schema, auth_schema):
        if not _IDENTIFIER.match(name):
            raise ImportRefused([f"Not a schema name: {name!r}"])
    if fetch is not None and not _is_bucket_prefix(image_url_prefix):
        raise ImportRefused(
            ["Images: give the old bucket's https address, ending in '/', as the image prefix."]
        )
    store = await tenancy_repository.get_active_store(session, store_id=store_id)
    if store is None:
        raise ImportRefused(["No active store with that id."])
    scope = PublicStore(tenant_id=store.tenant_id, store_id=store.id)
    run = _Run(session, scope, src=f'"{source_schema}"', auth=f'"{auth_schema}"')
    report = ImportReport()

    await run.check_sources_exist(source_schema, auth_schema)
    await run.prepare()
    await run.check_target_is_empty()
    await run.check_data_fits()
    await run.copy_images(report, fetch, storage, image_url_prefix or "")
    await run.write(report)
    await run.verify(report)
    return report


class _Run:
    def __init__(self, session: AsyncSession, scope: PublicStore, *, src: str, auth: str) -> None:
        self.session = session
        self.scope = scope
        self.names = {
            "src": src,
            "auth": auth,
            "app": f'"{SCHEMA}"',
            "T": "CAST(:tenant AS uuid)",
            "S": "CAST(:store AS uuid)",
        }

    def _sql(self, statement: str) -> str:
        return statement.format(**self.names)

    async def run(self, statement: str, **params: object) -> int:
        result = await self.session.execute(
            text(self._sql(statement)),
            {"tenant": self.scope.tenant_id, "store": self.scope.store_id, **params},
        )
        return max(result.rowcount, 0)  # type: ignore[attr-defined]

    async def value(self, statement: str, **params: object) -> object:
        return await self.session.scalar(
            text(self._sql(statement)),
            {"tenant": self.scope.tenant_id, "store": self.scope.store_id, **params},
        )

    async def count(self, statement: str) -> int:
        return int(await self.value(statement) or 0)  # type: ignore[call-overload]

    # --- checks before writing ---------------------------------------------------

    async def check_sources_exist(self, source_schema: str, auth_schema: str) -> None:
        wanted = [f"{source_schema}.{table}" for table in SOURCE_TABLES]
        wanted.append(f"{auth_schema}.users")
        missing = [
            name
            for name in wanted
            if await self.session.scalar(text("SELECT to_regclass(:name)"), {"name": name}) is None
        ]
        if missing:
            raise ImportRefused([f"Old table not found: {name}" for name in missing])

    async def prepare(self) -> None:
        """Temporary helpers; they disappear with the transaction or the connection."""
        await self.run(
            """
            CREATE OR REPLACE FUNCTION pg_temp.uuid7_at(ts timestamptz) RETURNS uuid
            LANGUAGE sql VOLATILE AS $$
              SELECT encode(
                set_bit(set_bit(
                  overlay(uuid_send(gen_random_uuid())
                    PLACING substring(int8send((extract(epoch FROM ts) * 1000)::bigint) FROM 3)
                    FROM 1 FOR 6),
                  52, 1), 53, 1),
                'hex')::uuid
            $$
            """
        )
        for table in ("m_user", "m_image", "m_category", "m_item", "m_gone", "m_order"):
            await self.run(f"DROP TABLE IF EXISTS pg_temp.{table}")
        await self.run(
            """
            CREATE TEMP TABLE m_user ON COMMIT DROP AS
            SELECT u.id AS old_id,
                   u.id::text AS subject,
                   nullif(coalesce(p.phone, u.phone), '') AS phone,
                   nullif(coalesce(p.email, u.email), '') AS email,
                   nullif(p.full_name, '') AS full_name,
                   p.role::text AS role,
                   coalesce(p.created_at, u.created_at, now()) AS created_at,
                   NULL::uuid AS new_id
            FROM {auth}.users u LEFT JOIN {src}.profiles p ON p.id = u.id
            """
        )
        await self.run("CREATE TEMP TABLE m_image (url text PRIMARY KEY, path text) ON COMMIT DROP")

    async def check_target_is_empty(self) -> None:
        for table in ("categories", "items", "orders", "banners"):
            # Table names from the fixed list above.
            sql = f"SELECT count(*) FROM {{app}}.{table} WHERE store_id = {{S}}"  # noqa: S608
            if await self.count(sql):
                raise ImportRefused(
                    [f"The store already has {table}. Import only into a new, empty store."]
                )

    async def check_data_fits(self) -> None:
        problems: list[str] = []
        for table, column, limit in _LENGTH_LIMITS:
            # Names and numbers from _LENGTH_LIMITS, not from input.
            sql = f"SELECT count(*) FROM {table} WHERE length({column}) > {limit}"  # noqa: S608
            too_long = await self.count(sql)
            if too_long:
                label = table.replace("{src}.", "")
                problems.append(f"{too_long} {label}.{column} longer than {limit} characters")

        bad_totals = await self.value(
            """
            SELECT string_agg(order_no::text, ', ' ORDER BY order_no) FROM {src}.orders
            WHERE round(total * 100) <> round(subtotal * 100) + round(delivery_fee * 100)
            """
        )
        if bad_totals:
            problems.append(f"Orders whose total is not subtotal + delivery fee: {bad_totals}")
        if await self.count("SELECT count(*) FROM {src}.orders WHERE order_no > 2147483647"):
            problems.append("Order numbers above 2147483647 do not fit")
        if await self.count("SELECT count(*) FROM {src}.items WHERE mrp < 0"):
            problems.append("Items with a negative MRP")
        if await self.count(
            """
            SELECT count(*) FROM {src}.store_settings s, unnest(s.delivery_pincodes) p
            WHERE length(p) > 10
            """
        ):
            problems.append("Delivery pincodes longer than 10 characters")
        if problems:
            raise ImportRefused(problems)

    # --- images ----------------------------------------------------------------

    async def copy_images(
        self, report: ImportReport, fetch: Fetch | None, storage: MediaStorage | None, prefix: str
    ) -> None:
        urls = list(
            await self.session.scalars(
                text(
                    self._sql(
                        """
                        SELECT image_url FROM {src}.categories WHERE image_url <> ''
                        UNION SELECT image_url FROM {src}.items WHERE image_url <> ''
                        UNION SELECT image_url FROM {src}.banners WHERE image_url <> ''
                        ORDER BY 1
                        """
                    )
                )
            )
        )
        report.images_found = len(urls)
        if fetch is None:
            return
        for url in urls:
            if not url.startswith(prefix) or ".." in url[len(prefix) :]:
                report.image_failures.append(f"{url}: not in the old image bucket, not downloaded")
                continue
            try:
                data = await fetch(url)
                content_type, extension = detect_image_type(data)
                path = new_image_path(self.scope, extension)
                if storage is not None:
                    await storage.save(path, data, content_type)
            except (httpx.HTTPError, StorageError) as exc:
                report.image_failures.append(f"{url}: {exc}")
                continue
            except AppError as exc:
                report.image_failures.append(f"{url}: {exc.title}")
                continue
            await self.run(
                "INSERT INTO m_image (url, path) VALUES (:url, :path)", url=url, path=path
            )
            report.images_copied += 1

    # --- writing ---------------------------------------------------------------

    async def write(self, report: ImportReport) -> None:
        imported = report.imported
        skipped = report.skipped

        await self.run(
            """
            INSERT INTO {app}.users AS t
              (id, auth_subject, phone, email, full_name, created_at, updated_at)
            SELECT pg_temp.uuid7_at(created_at), subject, phone, email, full_name,
                   created_at, created_at
            FROM m_user
            ON CONFLICT (auth_subject) DO UPDATE SET
              phone = coalesce(t.phone, excluded.phone),
              email = coalesce(t.email, excluded.email),
              full_name = coalesce(t.full_name, excluded.full_name)
            """
        )
        imported["users"] = await self.run(
            "UPDATE m_user m SET new_id = u.id FROM {app}.users u WHERE u.auth_subject = m.subject"
        )

        people = await self.session.execute(
            text(
                """
                SELECT role, coalesce(full_name, email, phone, '(no name)'), subject
                FROM m_user WHERE role IN ('owner', 'staff', 'delivery') ORDER BY role, 2
                """
            )
        )
        report.staff = [f"{role:<9}{name}  ({subject})" for role, name, subject in people.all()]
        imported["staff memberships"] = await self.run(
            """
            INSERT INTO {app}.memberships
              (id, tenant_id, store_id, user_id, role, created_at, updated_at)
            SELECT pg_temp.uuid7_at(created_at), {T}, {S}, new_id, role, created_at, created_at
            FROM m_user WHERE role IN ('owner', 'staff', 'delivery')
            ON CONFLICT (store_id, user_id) DO NOTHING
            """
        )

        await self.run(
            """
            UPDATE {app}.stores s SET name = o.store_name
            FROM {src}.store_settings o WHERE s.id = {S} AND o.id = 1
            """
        )
        imported["store settings"] = await self.run(
            """
            INSERT INTO {app}.store_settings AS t
              (store_id, tenant_id, phone, address, is_open, delivery_enabled, pickup_enabled,
               cod_enabled, online_payment_enabled, delivery_fee_paise, free_delivery_above_paise,
               min_order_paise, delivery_pincodes, created_at, updated_at)
            SELECT {S}, {T}, nullif(phone, ''), nullif(address, ''), is_open, delivery_enabled,
                   pickup_enabled, cod_enabled, online_payment_enabled,
                   round(delivery_fee * 100)::bigint, round(free_delivery_above * 100)::bigint,
                   round(min_order_amount * 100)::bigint, delivery_pincodes::varchar(10)[],
                   updated_at, updated_at
            FROM {src}.store_settings WHERE id = 1
            ON CONFLICT (store_id) DO UPDATE SET
              phone = excluded.phone, address = excluded.address, is_open = excluded.is_open,
              delivery_enabled = excluded.delivery_enabled,
              pickup_enabled = excluded.pickup_enabled, cod_enabled = excluded.cod_enabled,
              online_payment_enabled = excluded.online_payment_enabled,
              delivery_fee_paise = excluded.delivery_fee_paise,
              free_delivery_above_paise = excluded.free_delivery_above_paise,
              min_order_paise = excluded.min_order_paise,
              delivery_pincodes = excluded.delivery_pincodes, updated_at = excluded.updated_at
            """
        )

        await self.run(
            """
            CREATE TEMP TABLE m_category ON COMMIT DROP AS
            SELECT id AS old_id, pg_temp.uuid7_at(created_at) AS new_id FROM {src}.categories
            """
        )
        imported["categories"] = await self.run(
            """
            INSERT INTO {app}.categories
              (id, tenant_id, store_id, external_id, name, image_path, sort_order, is_active,
               created_at, updated_at)
            SELECT m.new_id, {T}, {S}, nullif(c.external_id, ''), c.name, i.path, c.sort_order,
                   c.is_active, c.created_at, c.updated_at
            FROM {src}.categories c
            JOIN m_category m ON m.old_id = c.id
            LEFT JOIN m_image i ON i.url = c.image_url
            """
        )

        await self.run(
            """
            CREATE TEMP TABLE m_item ON COMMIT DROP AS
            SELECT id AS old_id, pg_temp.uuid7_at(created_at) AS new_id FROM {src}.items
            """
        )
        imported["items"] = await self.run(
            """
            INSERT INTO {app}.items
              (id, tenant_id, store_id, external_id, barcode, name, description, category_id,
               brand, unit, mrp_paise, price_paise, stock, reserved, gst_rate, image_path,
               is_active, is_featured, discontinued, source, synced_at, created_at, updated_at)
            SELECT m.new_id, {T}, {S}, nullif(i.external_id, ''), nullif(i.barcode, ''), i.name,
                   i.description, mc.new_id, i.brand, i.unit, round(i.mrp * 100)::bigint,
                   round(i.price * 100)::bigint, i.stock, 0, i.gst_rate, im.path, i.is_active,
                   i.is_featured, i.discontinued,
                   CASE i.source::text WHEN 'turnover' THEN 'sync' ELSE 'manual' END,
                   i.synced_at, i.created_at, i.updated_at
            FROM {src}.items i
            JOIN m_item m ON m.old_id = i.id
            LEFT JOIN m_category mc ON mc.old_id = i.category_id
            LEFT JOIN m_image im ON im.url = i.image_url
            """
        )
        await self.run(
            """
            CREATE TEMP TABLE m_gone ON COMMIT DROP AS
            SELECT oi.name, oi.unit, pg_temp.uuid7_at(min(o.created_at)) AS new_id
            FROM {src}.order_items oi JOIN {src}.orders o ON o.id = oi.order_id
            WHERE oi.item_id IS NULL
            GROUP BY oi.name, oi.unit
            """
        )
        imported["items for deleted lines"] = await self.run(
            """
            INSERT INTO {app}.items
              (id, tenant_id, store_id, name, unit, mrp_paise, price_paise, stock, reserved,
               gst_rate, is_active, is_featured, discontinued, source, created_at, updated_at)
            SELECT new_id, {T}, {S}, name, unit, 0, 0, 0, 0, 0, false, false, true, 'manual',
                   now(), now()
            FROM m_gone
            """
        )

        imported["banners"] = await self.run(
            """
            INSERT INTO {app}.banners
              (id, tenant_id, store_id, title, image_path, category_id, sort_order, is_active,
               created_at, updated_at)
            SELECT pg_temp.uuid7_at(b.created_at), {T}, {S}, b.title, im.path, mc.new_id,
                   b.sort_order, b.is_active, b.created_at, b.created_at
            FROM {src}.banners b
            JOIN m_image im ON im.url = b.image_url
            LEFT JOIN m_category mc ON mc.old_id = b.category_id
            """
        )
        skipped["banners without image"] = (
            await self.count("SELECT count(*) FROM {src}.banners") - imported["banners"]
        )

        imported["addresses"] = await self.run(
            """
            INSERT INTO {app}.addresses
              (id, user_id, label, recipient_name, phone, line1, line2, landmark, city, state,
               pincode, is_default, created_at, updated_at)
            SELECT pg_temp.uuid7_at(a.created_at), mu.new_id, a.label, a.recipient_name, a.phone,
                   a.line1, a.line2, a.landmark, a.city, a.state, a.pincode, a.is_default,
                   a.created_at, a.created_at
            FROM {src}.addresses a JOIN m_user mu ON mu.old_id = a.user_id
            """
        )

        await self.run(
            """
            CREATE TEMP TABLE m_order ON COMMIT DROP AS
            SELECT id AS old_id, pg_temp.uuid7_at(created_at) AS new_id FROM {src}.orders
            """
        )
        imported["orders"] = await self.run(
            """
            INSERT INTO {app}.orders
              (id, tenant_id, store_id, order_no, user_id, status, fulfillment, payment_method,
               payment_status, subtotal_paise, delivery_fee_paise, total_paise, address,
               customer_name, customer_phone, notes, idempotency_key, request_hash,
               payment_expires_at, stock_reserved, created_at, updated_at)
            SELECT m.new_id, {T}, {S}, o.order_no, mu.new_id, o.status::text, o.fulfillment::text,
                   o.payment_method::text, o.payment_status::text,
                   round(o.subtotal * 100)::bigint, round(o.delivery_fee * 100)::bigint,
                   round(o.total * 100)::bigint,
                   CASE WHEN o.address IS NOT NULL THEN jsonb_build_object(
                     'label', o.address -> 'label',
                     'recipient_name', o.address -> 'recipient_name',
                     'phone', o.address -> 'phone',
                     'line1', o.address -> 'line1',
                     'line2', o.address -> 'line2',
                     'landmark', o.address -> 'landmark',
                     'city', o.address -> 'city',
                     'state', o.address -> 'state',
                     'pincode', o.address -> 'pincode') END,
                   o.customer_name, o.customer_phone, o.notes,
                   'legacy-' || o.id::text, 'legacy',
                   CASE WHEN o.status::text = 'pending_payment' THEN
                     o.created_at + make_interval(mins => coalesce(ss.payment_window_minutes, 15))
                   END,
                   false, o.created_at, o.updated_at
            FROM {src}.orders o
            JOIN m_order m ON m.old_id = o.id
            JOIN m_user mu ON mu.old_id = o.user_id
            LEFT JOIN {app}.store_settings ss ON ss.store_id = {S}
            """
        )
        await self.run(
            """
            INSERT INTO {app}.order_counters AS t (store_id, last_number)
            SELECT {S}, max(order_no) FROM {src}.orders HAVING count(*) > 0
            ON CONFLICT (store_id) DO UPDATE
              SET last_number = greatest(t.last_number, excluded.last_number)
            """
        )
        imported["order lines"] = await self.run(
            """
            INSERT INTO {app}.order_items
              (id, order_id, item_id, name, unit, price_paise, mrp_paise, qty, line_total_paise)
            SELECT pg_temp.uuid7_at(o.created_at), mo.new_id, coalesce(mi.new_id, g.new_id),
                   oi.name, oi.unit, round(oi.price * 100)::bigint, round(oi.mrp * 100)::bigint,
                   oi.qty, round(oi.line_total * 100)::bigint
            FROM {src}.order_items oi
            JOIN {src}.orders o ON o.id = oi.order_id
            JOIN m_order mo ON mo.old_id = oi.order_id
            LEFT JOIN m_item mi ON mi.old_id = oi.item_id
            LEFT JOIN m_gone g
              ON oi.item_id IS NULL AND g.name = oi.name AND g.unit IS NOT DISTINCT FROM oi.unit
            """
        )
        imported["order history entries"] = await self.run(
            """
            INSERT INTO {app}.order_events
              (id, order_id, from_status, to_status, actor, note, created_at)
            SELECT pg_temp.uuid7_at(o.updated_at), m.new_id, NULL, o.status::text, 'system',
                   'Imported from the old system', o.updated_at
            FROM {src}.orders o JOIN m_order m ON m.old_id = o.id
            """
        )

        imported["payments"] = await self.run(
            """
            INSERT INTO {app}.payments
              (id, tenant_id, store_id, order_id, provider, provider_order_id,
               provider_payment_id, amount_paise, status, raw, created_at, updated_at)
            SELECT pg_temp.uuid7_at(p.created_at), {T}, {S}, mo.new_id, p.provider,
                   p.provider_order_id, p.provider_payment_id, round(p.amount * 100)::bigint,
                   p.status::text, p.raw, p.created_at, p.updated_at
            FROM {src}.payments p JOIN m_order mo ON mo.old_id = p.order_id
            WHERE p.provider_order_id IS NOT NULL
            """
        )
        skipped["payments never sent"] = await self.count(
            "SELECT count(*) FROM {src}.payments WHERE provider_order_id IS NULL"
        )

        imported["staff notices"] = await self.run(
            """
            INSERT INTO {app}.staff_notices
              (id, tenant_id, store_id, kind, order_id, title, body, created_at, read_at)
            SELECT pg_temp.uuid7_at(n.created_at), {T}, {S}, n.kind, mo.new_id, n.title, n.body,
                   n.created_at, n.read_at
            FROM {src}.staff_notifications n LEFT JOIN m_order mo ON mo.old_id = n.order_id
            """
        )

        imported["customer device tokens"] = await self.run(
            """
            INSERT INTO {app}.device_tokens (token, user_id, app, platform, updated_at)
            SELECT d.token, mu.new_id, d.app, d.platform, d.updated_at
            FROM {src}.device_tokens d JOIN m_user mu ON mu.old_id = d.user_id
            WHERE d.app = 'customer'
            ON CONFLICT (token) DO NOTHING
            """
        )
        skipped["dashboard device tokens"] = await self.count(
            "SELECT count(*) FROM {src}.device_tokens WHERE app <> 'customer'"
        )

    # --- checks after writing --------------------------------------------------

    async def verify(self, report: ImportReport) -> None:
        """Counts and money in the new tables must match the old ones exactly."""
        checks = {
            "users": (
                "SELECT count(*) FROM {auth}.users",
                "SELECT count(*) FROM m_user WHERE new_id IS NOT NULL",
            ),
            "categories": (
                "SELECT count(*) FROM {src}.categories",
                "SELECT count(*) FROM {app}.categories WHERE store_id = {S}",
            ),
            "items": (
                "SELECT (SELECT count(*) FROM {src}.items) + (SELECT count(*) FROM m_gone)",
                "SELECT count(*) FROM {app}.items WHERE store_id = {S}",
            ),
            "addresses": (
                "SELECT count(*) FROM {src}.addresses",
                "SELECT count(*) FROM {app}.addresses a JOIN m_user m ON m.new_id = a.user_id",
            ),
            "orders": (
                "SELECT count(*) FROM {src}.orders",
                "SELECT count(*) FROM {app}.orders WHERE store_id = {S}",
            ),
            "order totals (paise)": (
                "SELECT coalesce(sum(round(total * 100)), 0) FROM {src}.orders",
                "SELECT coalesce(sum(total_paise), 0) FROM {app}.orders WHERE store_id = {S}",
            ),
            "order lines": (
                "SELECT count(*) FROM {src}.order_items",
                """SELECT count(*) FROM {app}.order_items oi
                   JOIN {app}.orders o ON o.id = oi.order_id WHERE o.store_id = {S}""",
            ),
            "line totals (paise)": (
                "SELECT coalesce(sum(round(line_total * 100)), 0) FROM {src}.order_items",
                """SELECT coalesce(sum(oi.line_total_paise), 0) FROM {app}.order_items oi
                   JOIN {app}.orders o ON o.id = oi.order_id WHERE o.store_id = {S}""",
            ),
            "paid amounts (paise)": (
                """SELECT coalesce(sum(round(amount * 100)), 0) FROM {src}.payments
                   WHERE provider_order_id IS NOT NULL""",
                "SELECT coalesce(sum(amount_paise), 0) FROM {app}.payments WHERE store_id = {S}",
            ),
            "staff notices": (
                "SELECT count(*) FROM {src}.staff_notifications",
                "SELECT count(*) FROM {app}.staff_notices WHERE store_id = {S}",
            ),
        }
        problems: list[str] = []
        for name, (old_sql, new_sql) in checks.items():
            old, new = await self.count(old_sql), await self.count(new_sql)
            if old != new:
                problems.append(f"{name}: old system has {old}, new system has {new}")
        if problems:
            raise ImportRefused(problems)


def _is_bucket_prefix(prefix: str | None) -> bool:
    return prefix is not None and prefix.startswith("https://") and prefix.endswith("/")


async def http_fetch(client: httpx.AsyncClient, url: str) -> bytes:
    """Downloads one image, refusing anything over 10 MB."""
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data += chunk
            if len(data) > MAX_FETCHED_IMAGE_BYTES:
                raise httpx.HTTPError("larger than 10 MB")
        return bytes(data)
