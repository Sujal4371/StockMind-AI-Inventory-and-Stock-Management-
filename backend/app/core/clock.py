"""The time business services record: real time, unless a replay sets it.

Services stamp events (approved_at, released_at, posted_at, alert times, status history)
with `clock.now()`. Normally that is the wall clock. The synthetic data generator replays
three years of history and wraps each simulated event in `clock.frozen_at(moment)`, so the
records say when the simulated event happened rather than when the seed script ran.

While frozen, each call advances by one millisecond, so several changes made in one step
(e.g. submit then approve) keep their order.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta

_frozen: ContextVar[list[datetime] | None] = ContextVar("stockmind_clock", default=None)
_TICK = timedelta(milliseconds=1)


def now() -> datetime:
    state = _frozen.get()
    if state is None:
        return datetime.now(UTC)
    state[0] += _TICK
    return state[0]


@contextmanager
def frozen_at(moment: datetime) -> Iterator[None]:
    if moment.tzinfo is None:
        raise ValueError("frozen_at needs a timezone-aware datetime")
    token = _frozen.set([moment])
    try:
        yield
    finally:
        _frozen.reset(token)
