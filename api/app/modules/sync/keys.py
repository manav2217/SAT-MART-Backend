"""Agent keys: how they are made, read and checked.

A key looks like `sm_agent_<prefix>_<secret>`. The prefix finds the row and
is safe to show; the secret is shown once, when the key is created. Only the
SHA-256 of the whole key is stored.
"""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

_KEY = re.compile(r"^sm_agent_(?P<prefix>[0-9a-f]{12})_[0-9a-f]{64}$")


@dataclass(frozen=True)
class NewKey:
    key: str
    prefix: str
    key_hash: str


def generate() -> NewKey:
    prefix = secrets.token_hex(6)
    key = f"sm_agent_{prefix}_{secrets.token_hex(32)}"
    return NewKey(key=key, prefix=prefix, key_hash=hash_key(key))


def prefix_of(key: str) -> str | None:
    """The prefix, or None when the text is not shaped like an agent key."""
    match = _KEY.fullmatch(key)
    return match["prefix"] if match else None


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def matches(key: str, key_hash: str) -> bool:
    return hmac.compare_digest(hash_key(key), key_hash)
