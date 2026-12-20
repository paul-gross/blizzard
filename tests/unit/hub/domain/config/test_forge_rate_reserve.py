"""A forge's rate reserve: the defaults, the range and pair rules on every write, and clearing (unit tier)."""

from __future__ import annotations

import pytest

from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.forges import (
    DEFAULT_RATE_RESERVE,
    ForgeEdit,
    ForgeFields,
    ForgeRateReserveInverted,
    RateReserve,
    canonical_fields,
    merge,
)

_BASE = "https://ghe.example/api/v3"


def _fields(watching: int | None = None, sweeping: int | None = None) -> ForgeFields:
    return ForgeFields(_BASE, None, watching, sweeping)


def test_unset_reserves_read_the_default() -> None:
    assert _fields().rate_reserve == DEFAULT_RATE_RESERVE == RateReserve(watching_pct=20, sweeping_pct=40)
    assert _fields(watching=5).rate_reserve == RateReserve(watching_pct=5, sweeping_pct=40)
    assert _fields(sweeping=90).rate_reserve == RateReserve(watching_pct=20, sweeping_pct=90)


@pytest.mark.parametrize(
    ("edit", "field"),
    [
        (ForgeEdit(rate_reserve_watching_pct=-1), "rate_reserve_watching_pct"),
        (ForgeEdit(rate_reserve_watching_pct=101), "rate_reserve_watching_pct"),
        (ForgeEdit(rate_reserve_sweeping_pct=-1), "rate_reserve_sweeping_pct"),
        (ForgeEdit(rate_reserve_sweeping_pct=101), "rate_reserve_sweeping_pct"),
    ],
)
def test_a_reserve_outside_a_percentage_is_refused_on_its_field(edit: ForgeEdit, field: str) -> None:
    with pytest.raises(ConfigFieldError) as raised:
        merge(_fields(), edit)
    assert raised.value.field == field


@pytest.mark.parametrize(("watching", "sweeping"), [(50, None), (None, 19), (60, 30)])
def test_a_write_breaking_the_pair_is_refused_naming_both_fields(watching: int | None, sweeping: int | None) -> None:
    with pytest.raises(ForgeRateReserveInverted) as raised:
        canonical_fields(_fields(watching, sweeping))
    assert raised.value.code == "rate_reserve_inverted"
    assert raised.value.field == "rate_reserve_sweeping_pct"
    assert "rate_reserve_watching_pct" in raised.value.message
    assert "rate_reserve_sweeping_pct" in raised.value.message


@pytest.mark.parametrize(("watching", "sweeping"), [(0, 0), (100, 100), (40, None), (None, 20)])
def test_the_bounds_and_an_equal_pair_are_kept(watching: int | None, sweeping: int | None) -> None:
    assert canonical_fields(_fields(watching, sweeping)) == _fields(watching, sweeping)


def test_clearing_one_side_judges_it_at_its_default() -> None:
    with pytest.raises(ForgeRateReserveInverted):
        merge(_fields(50, 60), ForgeEdit(rate_reserve_sweeping_pct=None))


def test_an_edit_leaves_an_absent_reserve_and_clearing_both_reads_the_default() -> None:
    held = _fields(30, 60)

    assert merge(held, ForgeEdit(web_base="https://code.example")).rate_reserve == RateReserve(30, 60)
    cleared = merge(held, ForgeEdit(rate_reserve_watching_pct=None, rate_reserve_sweeping_pct=None))
    assert cleared == _fields()
    assert cleared.rate_reserve == DEFAULT_RATE_RESERVE
