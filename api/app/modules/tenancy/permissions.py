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
    CATALOGUE_READ = "catalogue:read"
    CATALOGUE_MANAGE = "catalogue:manage"
    SYNC_READ = "sync:read"
    SYNC_MANAGE = "sync:manage"
    SETTINGS_MANAGE = "settings:manage"


_EVERYONE = frozenset({Permission.STORE_READ, Permission.CATALOGUE_READ})
_SHOP_FLOOR = _EVERYONE | {Permission.CATALOGUE_MANAGE, Permission.SYNC_READ}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: _SHOP_FLOOR
    | {
        Permission.MEMBERS_READ,
        Permission.MEMBERS_MANAGE,
        Permission.SYNC_MANAGE,
        Permission.SETTINGS_MANAGE,
    },
    Role.MANAGER: _SHOP_FLOOR | {Permission.MEMBERS_READ, Permission.SETTINGS_MANAGE},
    Role.STAFF: _SHOP_FLOOR,
    Role.DELIVERY: _EVERYONE,
}


def role_allows(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
