"""Time helpers: quarters and hours in Swiss local time."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from .const import SWISS_TZ

HOUR = timedelta(hours=1)
_QUARTER_RE = re.compile(r"^(\d{4})-?Q([1-4])$")


@dataclass(frozen=True, order=True, slots=True)
class Quarter:
    """A calendar quarter in Europe/Zurich local time."""

    year: int
    quarter: int

    def __post_init__(self) -> None:
        """Validate the quarter number."""
        if not 1 <= self.quarter <= 4:
            raise ValueError(f"Invalid quarter: {self.quarter}")

    def __str__(self) -> str:
        """Return the quarter as ``YYYY-Qn``."""
        return f"{self.year}-Q{self.quarter}"

    @classmethod
    def parse(cls, value: str) -> Quarter:
        """Parse ``YYYY-Qn`` or ``YYYYQn``."""
        match = _QUARTER_RE.match(value.strip())
        if match is None:
            raise ValueError(f"Invalid quarter: {value!r}")
        return cls(int(match.group(1)), int(match.group(2)))

    @classmethod
    def of_date(cls, day: date) -> Quarter:
        """Return the quarter containing a local calendar date."""
        return cls(day.year, (day.month - 1) // 3 + 1)

    @classmethod
    def of(cls, moment: datetime) -> Quarter:
        """Return the quarter containing an aware datetime (in Swiss time)."""
        return cls.of_date(local_date(moment))

    @property
    def first_day(self) -> date:
        """First local day of the quarter."""
        return date(self.year, 3 * (self.quarter - 1) + 1, 1)

    def next(self) -> Quarter:
        """Return the following quarter."""
        if self.quarter == 4:
            return Quarter(self.year + 1, 1)
        return Quarter(self.year, self.quarter + 1)

    def previous(self) -> Quarter:
        """Return the preceding quarter."""
        if self.quarter == 1:
            return Quarter(self.year - 1, 4)
        return Quarter(self.year, self.quarter - 1)

    @property
    def start(self) -> datetime:
        """Start of the quarter as aware UTC datetime."""
        return local_midnight_utc(self.first_day)

    @property
    def end(self) -> datetime:
        """End (exclusive) of the quarter as aware UTC datetime."""
        return self.next().start

    def hours(self) -> Iterator[datetime]:
        """Iterate over all UTC hour starts of the quarter."""
        return iter_hours(self.start, self.end)


def ensure_aware(moment: datetime) -> datetime:
    """Raise if a datetime is naive; return it unchanged otherwise."""
    if moment.tzinfo is None or moment.tzinfo.utcoffset(moment) is None:
        raise ValueError("Naive datetime is not allowed")
    return moment


def local_date(moment: datetime) -> date:
    """Return the Swiss local calendar date of an aware datetime."""
    return ensure_aware(moment).astimezone(SWISS_TZ).date()


def local_midnight_utc(day: date) -> datetime:
    """Return local midnight of a date as aware UTC datetime."""
    return datetime.combine(day, time(0), tzinfo=SWISS_TZ).astimezone(UTC)


def floor_hour(moment: datetime) -> datetime:
    """Round an aware datetime down to the full UTC hour."""
    moment = ensure_aware(moment).astimezone(UTC)
    return moment.replace(minute=0, second=0, microsecond=0)


def ceil_hour(moment: datetime) -> datetime:
    """Round an aware datetime up to the full UTC hour."""
    floored = floor_hour(moment)
    return floored if floored == moment.astimezone(UTC) else floored + HOUR


def iter_hours(start: datetime, end: datetime) -> Iterator[datetime]:
    """Iterate over UTC hour starts in ``[start, end)``."""
    current = floor_hour(start)
    end_utc = ensure_aware(end).astimezone(UTC)
    while current < end_utc:
        yield current
        current += HOUR


def quarters_between(start: datetime, end: datetime) -> list[Quarter]:
    """Return all quarters touched by ``[start, end)``."""
    if end <= start:
        return []
    first = Quarter.of(start)
    last = Quarter.of(end - timedelta(microseconds=1))
    result = [first]
    while result[-1] < last:
        result.append(result[-1].next())
    return result
