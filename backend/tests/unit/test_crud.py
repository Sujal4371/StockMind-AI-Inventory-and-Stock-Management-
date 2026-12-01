"""run_with_retry: retries deadlocks and serialization failures, nothing else."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError

from app.core.crud import run_with_retry, sqlstate


class _Orig(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.sqlstate = code


def _db_error(code: str) -> DBAPIError:
    return DBAPIError("UPDATE inventory_balances ...", {}, _Orig(code))


class _FakeSession:
    def __init__(self) -> None:
        self.rollbacks = 0

    async def rollback(self) -> None:
        self.rollbacks += 1


@pytest.mark.parametrize("code", ["40P01", "40001"])
async def test_retries_then_succeeds(code: str) -> None:
    db = _FakeSession()
    calls = 0

    async def work() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise _db_error(code)
        return "done"

    assert await run_with_retry(db, work) == "done"  # type: ignore[arg-type]
    assert (calls, db.rollbacks) == (3, 2)


async def test_gives_up_after_the_last_attempt() -> None:
    db = _FakeSession()

    async def work() -> Any:
        raise _db_error("40P01")

    with pytest.raises(DBAPIError):
        await run_with_retry(db, work, attempts=2)  # type: ignore[arg-type]
    assert db.rollbacks == 1


async def test_other_errors_are_not_retried() -> None:
    db = _FakeSession()
    calls = 0

    async def work() -> Any:
        nonlocal calls
        calls += 1
        raise _db_error("23505")  # unique violation: retrying can't help

    with pytest.raises(DBAPIError):
        await run_with_retry(db, work)  # type: ignore[arg-type]
    assert (calls, db.rollbacks) == (1, 0)
    assert sqlstate(_db_error("23505")) == "23505"
    assert sqlstate(ValueError("x")) is None
