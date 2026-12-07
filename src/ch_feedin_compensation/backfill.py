"""Pure helpers for rewriting a cumulative compensation statistic.

The statistic holds one row per UTC hour with ``state`` = compensation of the
hour and ``sum`` = cumulative compensation. Invariant:
``sum[h] = sum[h-1] + state[h]``. A back-fill recomputes the states of a range
and rebuilds every sum from the range start up to the last existing row
(FSD appendix E). Nothing here performs I/O.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

ZERO = Decimal(0)
DEFAULT_TOLERANCE = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class StatRow:
    """One hourly row of the compensation statistic."""

    start: datetime
    state: Decimal
    sum: Decimal


@dataclass(frozen=True, slots=True)
class RewritePlan:
    """Rows to write and the effect of the rewrite on the range."""

    rows: tuple[StatRow, ...]
    old_total: Decimal
    new_total: Decimal

    @property
    def difference(self) -> Decimal:
        """Change of the compensation within the recomputed range."""
        return self.new_total - self.old_total

    @property
    def final_sum(self) -> Decimal | None:
        """Cumulative sum of the last row to be written."""
        return self.rows[-1].sum if self.rows else None


def plan_rewrite(
    anchor_sum: Decimal,
    existing: Sequence[StatRow],
    recomputed: Mapping[datetime, Decimal],
    range_start: datetime,
    range_end: datetime,
) -> RewritePlan:
    """Plan the rewrite of all rows from ``range_start`` on.

    * ``anchor_sum``: sum of the last row before ``range_start`` (0 if none).
    * ``existing``: current rows with ``start >= range_start``.
    * ``recomputed``: new hourly states for hours in ``[range_start, range_end)``.

    Hours in the range take the recomputed state (an existing hour that is not
    recomputed keeps its state). Hours after the range keep their state; their
    sums are rebuilt.
    """
    existing_by_start = {row.start: row for row in existing if row.start >= range_start}
    states: dict[datetime, Decimal] = {
        start: row.state for start, row in existing_by_start.items()
    }
    for start, value in recomputed.items():
        if not range_start <= start < range_end:
            raise ValueError(f"Recomputed hour {start} outside range")
        states[start] = value

    old_total = sum(
        (r.state for s, r in existing_by_start.items() if s < range_end), ZERO
    )
    new_total = sum((v for s, v in states.items() if s < range_end), ZERO)

    rows: list[StatRow] = []
    running = anchor_sum
    for start in sorted(states):
        running += states[start]
        rows.append(StatRow(start, states[start], running))
    return RewritePlan(tuple(rows), old_total, new_total)


def find_inconsistency(
    anchor_sum: Decimal,
    rows: Sequence[StatRow],
    tolerance: Decimal = DEFAULT_TOLERANCE,
) -> datetime | None:
    """Return the first hour whose sum breaks the invariant, if any."""
    running = anchor_sum
    for row in sorted(rows, key=lambda r: r.start):
        expected = running + row.state
        if abs(row.sum - expected) > tolerance:
            return row.start
        running = row.sum
    return None
