import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, conflict
from app.modules.identity import service as identity_service
from app.modules.identity.tokens import TokenClaims
from app.modules.tenancy import repository
from app.modules.tenancy.models import Membership, Store, Tenant
from app.modules.tenancy.permissions import Role

_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class CreatedTenant:
    tenant_id: UUID
    store_id: UUID
    owner_user_id: UUID


async def create_tenant_with_owner(
    session: AsyncSession,
    *,
    name: str,
    slug: str,
    owner_auth_subject: str,
    store_name: str | None = None,
    store_slug: str | None = None,
) -> CreatedTenant:
    """Onboards a business: the tenant, its first store and its owner."""
    store_slug = store_slug or slug
    for value in (slug, store_slug):
        if not _SLUG.match(value) or len(value) > 63:
            raise AppError(
                422,
                "tenant.invalid_slug",
                "Invalid slug",
                "Use lowercase letters, digits and single hyphens, e.g. sat-mart.",
            )
    if await repository.slug_taken(session, tenant_slug=slug, store_slug=store_slug):
        raise conflict("tenant.slug_taken", "That slug is already in use")

    owner = await identity_service.get_or_create_user(
        session, TokenClaims(subject=owner_auth_subject, phone=None, email=None)
    )
    tenant = Tenant(name=name, slug=slug)
    session.add(tenant)
    await session.flush()

    store = Store(tenant_id=tenant.id, name=store_name or name, slug=store_slug)
    session.add(store)
    await session.flush()

    session.add(
        Membership(tenant_id=tenant.id, store_id=store.id, user_id=owner.id, role=Role.OWNER)
    )
    await session.flush()
    return CreatedTenant(tenant_id=tenant.id, store_id=store.id, owner_user_id=owner.id)
