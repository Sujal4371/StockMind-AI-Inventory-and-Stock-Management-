"""Material requirement arithmetic (pure functions)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from app.production.requirements import (
    gross_requirement,
    net_requirement,
    per_unit_need,
    shortfall_now,
    still_needed,
)


def test_worked_example_500_shirts() -> None:
    # 500 units × 2 kg each × 5 % scrap = 1050 kg
    per = per_unit_need(D("2"), D("1"), D("5"))
    assert per == D("2.100000")
    assert gross_requirement(D("500"), per) == D("1050.0000")


@pytest.mark.parametrize(
    ("qty", "output_qty", "scrap", "expected"),
    [
        ("15", "1", "0", "15.000000"),
        ("0.5", "1", "2", "0.510000"),
        ("120", "100", "0", "1.200000"),  # BOM written per 100 units
        ("1", "3", "0", "0.333333"),
        ("1", "3", "10", "0.366667"),
    ],
)
def test_per_unit_need(qty: str, output_qty: str, scrap: str, expected: str) -> None:
    assert per_unit_need(D(qty), D(output_qty), D(scrap)) == D(expected)


@pytest.mark.parametrize("bad", [("1", "0", "0"), ("1", "1", "100"), ("1", "1", "-1")])
def test_per_unit_need_rejects_bad_inputs(bad: tuple[str, str, str]) -> None:
    with pytest.raises(ValueError):
        per_unit_need(*(D(x) for x in bad))


@pytest.mark.parametrize(
    ("needed", "reserved", "free", "scheduled", "short", "net"),
    [
        ("900", "400", "0", "0", "500", "500"),
        ("900", "400", "100", "250", "400", "150"),
        ("900", "900", "0", "0", "0", "0"),
        ("100", "0", "500", "0", "0", "0"),
        ("100", "0", "-20", "0", "100", "100"),  # negative free stock never helps
        ("100", "0", "0", "-50", "100", "100"),  # nor do negative receipts
        ("0", "0", "0", "0", "0", "0"),
    ],
)
def test_shortfall_and_net(
    needed: str, reserved: str, free: str, scheduled: str, short: str, net: str
) -> None:
    assert shortfall_now(D(needed), D(reserved), D(free)) == D(short)
    assert net_requirement(D(needed), D(reserved), D(free), D(scheduled)) == D(net)


def test_still_needed_never_negative() -> None:
    assert still_needed(D("100"), D("30")) == D("70.0000")
    assert still_needed(D("100"), D("130")) == D("0.0000")
