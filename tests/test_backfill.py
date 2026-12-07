from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from ch_feedin_compensation import StatRow, find_inconsistency, plan_rewrite

T0 = datetime(2026, 7, 1, tzinfo=UTC)
H = timedelta(hours=1)


def _rows(anchor: Decimal, states: list[str]) -> list[StatRow]:
    rows = []
    running = anchor
    for i, state in enumerate(states):
        running += Decimal(state)
        rows.append(StatRow(T0 + i * H, Decimal(state), running))
    return rows


def test_rewrite_middle_range_rebuilds_tail() -> None:
    existing = _rows(Decimal(100), ["1", "2", "3", "4", "5"])
    plan = plan_rewrite(
        Decimal(100),
        existing,
        {T0 + H: Decimal("2.5"), T0 + 2 * H: Decimal("3.5")},
        T0 + H,
        T0 + 3 * H,
    )
    assert [r.start for r in plan.rows] == [T0 + i * H for i in range(1, 5)]
    # Anchor passed is the sum before range start; here caller passes 100 for
    # simplicity, so rows rebuild from there.
    assert plan.old_total == Decimal(5)
    assert plan.new_total == Decimal(6)
    assert plan.difference == Decimal(1)
    assert [r.state for r in plan.rows] == [
        Decimal("2.5"),
        Decimal("3.5"),
        Decimal(4),
        Decimal(5),
    ]
    assert plan.final_sum == Decimal(115)
    assert find_inconsistency(Decimal(100), plan.rows) is None


def test_rewrite_example_from_fsd() -> None:
    """Q3/2026: provisional 84.00 CHF becomes 119.56 CHF (+35.56)."""
    anchor = Decimal("130.00")
    existing = [
        StatRow(T0, Decimal("84.00"), Decimal("214.00")),
        StatRow(T0 + 2000 * H, Decimal("46.00"), Decimal("260.00")),
    ]
    plan = plan_rewrite(anchor, existing, {T0: Decimal("119.56")}, T0, T0 + 1000 * H)
    assert plan.difference == Decimal("35.56")
    assert [r.sum for r in plan.rows] == [Decimal("249.56"), Decimal("295.56")]


def test_rewrite_rejects_hours_outside_range() -> None:
    with pytest.raises(ValueError, match="outside range"):
        plan_rewrite(Decimal(0), [], {T0 + 5 * H: Decimal(1)}, T0, T0 + H)


def test_rewrite_is_idempotent() -> None:
    existing = _rows(Decimal(0), ["1", "1", "1"])
    new = {T0: Decimal(2), T0 + H: Decimal(2)}
    first = plan_rewrite(Decimal(0), existing, new, T0, T0 + 2 * H)
    second = plan_rewrite(Decimal(0), list(first.rows), new, T0, T0 + 2 * H)
    assert first.rows == second.rows
    assert second.difference == 0


def test_find_inconsistency() -> None:
    rows = _rows(Decimal(10), ["1", "2", "3"])
    assert find_inconsistency(Decimal(10), rows) is None
    broken = [rows[0], StatRow(rows[1].start, rows[1].state, Decimal(99)), rows[2]]
    assert find_inconsistency(Decimal(10), broken) == rows[1].start
    assert find_inconsistency(Decimal(11), rows) == rows[0].start
