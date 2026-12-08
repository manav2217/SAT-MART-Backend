"""Primary key generation."""

import secrets
import threading
import time
from uuid import UUID

_lock = threading.Lock()
_last = 0


def uuid7() -> UUID:
    """A time-ordered UUID (RFC 9562, version 7).

    The first 48 bits are the Unix time in milliseconds, so new rows sort after
    old ones and index pages fill in order. The rest is random.

    Within one process the ids always increase, also inside a millisecond and
    if the clock steps back: rows written one after the other in a request
    (an order's history, queued notifications) sort in the order they were
    written. Different processes can still interleave inside a millisecond.
    """
    global _last
    milliseconds = time.time_ns() // 1_000_000
    value = (milliseconds & 0xFFFF_FFFF_FFFF) << 80
    value |= 0x7 << 76  # version
    value |= secrets.randbits(12) << 64
    value |= 0b10 << 62  # variant
    value |= secrets.randbits(62)
    with _lock:
        if value <= _last:
            # Step past the previous id by a random amount: still increasing,
            # still not guessable.
            value = _last + 1 + secrets.randbits(32)
        _last = value
    return UUID(int=value)
