"""Primary keys."""

import itertools
import time

import pytest

from app.core import ids


def test_ids_are_version_7_and_carry_the_time() -> None:
    before = time.time_ns() // 1_000_000
    value = ids.uuid7()
    after = time.time_ns() // 1_000_000

    assert (value.version, value.variant) == (7, "specified in RFC 4122")
    assert before <= value.int >> 80 <= after


def test_ids_made_one_after_the_other_always_increase() -> None:
    # Far more than fit in one millisecond.
    made = [ids.uuid7() for _ in range(20_000)]

    assert made == sorted(made)
    assert len(set(made)) == len(made)
    assert {value.version for value in made} == {7}


def test_ids_keep_increasing_when_the_clock_steps_back(monkeypatch: pytest.MonkeyPatch) -> None:
    last = ids.uuid7()
    an_hour_ago = time.time_ns() - 3_600 * 1_000_000_000
    monkeypatch.setattr(ids.time, "time_ns", lambda: an_hour_ago)

    made = [ids.uuid7() for _ in range(100)]

    assert made[0] > last
    assert made == sorted(made)
    # Not simply the previous id plus one: the next id cannot be guessed.
    steps = {b.int - a.int for a, b in itertools.pairwise(made)}
    assert len(steps) > 90
