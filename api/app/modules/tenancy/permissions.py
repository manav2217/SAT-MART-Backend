"""Roles and what each may do. The only place role checks are defined."""

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    MANAGER = "manager"
    STAFF = "staff"
    DELIVERY = "delivery"


class Permission(StrEnum):
    STORE_READ = "store:read"
    MEMBERS_READ = "members:read"
    MEMBERS_MANAGE = "members:manage"


_EVERYONE = frozenset({Permission.STORE_READ})

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: _EVERYONE | {Permission.MEMBERS_READ, Permission.MEMBERS_MANAGE},
    Role.MANAGER: _EVERYONE | {Permission.MEMBERS_READ},
    Role.STAFF: _EVERYONE,
    Role.DELIVERY: _EVERYONE,
}


def role_allows(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
