from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from ch_feedin_compensation.const import SWISS_TZ
from ch_feedin_compensation.timeutil import (
    Quarter,
    ceil_hour,
    floor_hour,
    iter_hours,
    local_date,
    quarters_between,
)


def test_quarter_bounds_are_local_midnight() -> None:
    q = Quarter(2026, 2)
    assert q.start == datetime(2026, 3, 31, 22, tzinfo=UTC)  # CEST
    assert q.end == datetime(2026, 6, 30, 22, tzinfo=UTC)
    assert Quarter(2026, 1).start == datetime(2025, 12, 31, 23, tzinfo=UTC)


@pytest.mark.parametrize(
    ("quarter", "hours"),
    [
        (Quarter(2026, 1), 90 * 24 - 1),  # spring forward on 29 March
        (Quarter(2026, 2), 91 * 24),
        (Quarter(2026, 3), 92 * 24),
        (Quarter(2026, 4), 92 * 24 + 1),  # fall back on 25 October
    ],
)
def test_quarter_hours_respect_dst(quarter: Quarter, hours: int) -> None:
    assert len(list(quarter.hours())) == hours


def test_parse_and_navigation() -> None:
    assert Quarter.parse("2026-Q3") == Quarter(2026, 3)
    assert Quarter.parse("2026Q3") == Quarter(2026, 3)
    assert str(Quarter(2026, 4).next()) == "2027-Q1"
    assert Quarter(2027, 1).previous() == Quarter(2026, 4)
    with pytest.raises(ValueError, match="Invalid quarter"):
        Quarter.parse("2026-Q5")
    with pytest.raises(ValueError, match="Invalid quarter"):
        Quarter(2026, 0)


def test_quarter_of_uses_local_time() -> None:
    # 2026-06-30 22:30 UTC is already 1 July local time.
    moment = datetime(2026, 6, 30, 22, 30, tzinfo=UTC)
    assert Quarter.of(moment) == Quarter(2026, 3)
    assert local_date(moment) == date(2026, 7, 1)


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError, match="Naive"):
        local_date(datetime(2026, 1, 1))


def test_floor_ceil_and_iter() -> None:
    moment = datetime(2026, 5, 1, 10, 15, tzinfo=SWISS_TZ)
    assert floor_hour(moment) == datetime(2026, 5, 1, 8, tzinfo=UTC)
    assert ceil_hour(moment) == datetime(2026, 5, 1, 9, tzinfo=UTC)
    exact = datetime(2026, 5, 1, 8, tzinfo=UTC)
    assert ceil_hour(exact) == exact
    hours = list(iter_hours(exact, exact + timedelta(hours=3)))
    assert len(hours) == 3


def test_quarters_between() -> None:
    start = Quarter(2026, 4).start
    end = Quarter(2027, 2).start
    assert quarters_between(start, end) == [Quarter(2026, 4), Quarter(2027, 1)]
    assert quarters_between(end, start) == []
