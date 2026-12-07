from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ch_feedin_compensation import (
    BillingMode,
    ConfigHistory,
    ConfigSnapshot,
    ForcedRule,
    LegalNotice,
    RuleId,
    Technology,
    effective_minimum_chf_kwh,
    minimum_rp,
    select_rule,
)


@pytest.mark.parametrize(
    ("technology", "kwp", "self_consumption", "expected"),
    [
        (Technology.PHOTOVOLTAIC, "10", True, Decimal(6)),
        (Technology.PHOTOVOLTAIC, "29.99", False, Decimal(6)),
        (Technology.PHOTOVOLTAIC, "30", True, Decimal(6)),
        (Technology.PHOTOVOLTAIC, "60", True, Decimal(3)),
        (Technology.PHOTOVOLTAIC, "40", True, Decimal("4.5")),
        (Technology.PHOTOVOLTAIC, "60", False, Decimal("6.2")),
        (Technology.PHOTOVOLTAIC, "149.9", False, Decimal("6.2")),
        (Technology.PHOTOVOLTAIC, "150", True, Decimal(0)),
        (Technology.PHOTOVOLTAIC, "150", False, Decimal(0)),
        (Technology.HYDRO, "100", True, Decimal(12)),
        (Technology.HYDRO, "150", True, Decimal(0)),
        (Technology.WIND, "10", True, Decimal(0)),
        (Technology.BIOMASS, "10", True, Decimal(0)),
    ],
)
def test_minimum(
    technology: Technology, kwp: str, self_consumption: bool, expected: Decimal
) -> None:
    assert minimum_rp(technology, Decimal(kwp), self_consumption) == expected


def test_minimum_requires_positive_capacity() -> None:
    with pytest.raises(ValueError, match="positive"):
        minimum_rp(Technology.PHOTOVOLTAIC, Decimal(0), True)


def test_minimum_override() -> None:
    config = ConfigSnapshot(date(2026, 1, 1), minimum_override_rp=Decimal(7))
    assert effective_minimum_chf_kwh(config) == Decimal("0.07")
    assert effective_minimum_chf_kwh(ConfigSnapshot(date(2026, 1, 1))) == Decimal(
        "0.06"
    )


def _rule(day: date, **kwargs: object) -> tuple[RuleId, tuple[LegalNotice, ...]]:
    decision = select_rule(day, ConfigSnapshot(date(2020, 1, 1), **kwargs))  # type: ignore[arg-type]
    return decision.rule, decision.notices


def test_rule_before_2026_none() -> None:
    assert _rule(date(2025, 12, 31))[0] is RuleId.NONE


def test_rule_2026() -> None:
    assert _rule(date(2026, 6, 1))[0] is RuleId.R2026
    assert _rule(date(2026, 12, 31), smart_meter_since=date(2020, 1, 1))[0] is (
        RuleId.R2026
    )


def test_rule_2027_with_smart_meter() -> None:
    assert _rule(date(2027, 1, 1), smart_meter_since=date(2025, 1, 1))[0] is (
        RuleId.R2027_SPOT
    )


def test_rule_2027_transition_existing_plant() -> None:
    assert _rule(date(2027, 6, 1))[0] is RuleId.R2027_TRANS


def test_transition_ends_on_smart_meter_installation() -> None:
    kwargs = {"smart_meter_since": date(2027, 5, 10)}
    assert _rule(date(2027, 5, 9), **kwargs)[0] is RuleId.R2027_TRANS
    assert _rule(date(2027, 5, 10), **kwargs)[0] is RuleId.R2027_SPOT


def test_new_plant_without_smart_meter_gets_spot_with_notice() -> None:
    rule, notices = _rule(date(2027, 3, 1), commissioning_date=date(2027, 2, 1))
    assert rule is RuleId.R2027_SPOT
    assert LegalNotice.NEW_PLANT_WITHOUT_SMART_METER in notices


def test_after_transition_without_smart_meter() -> None:
    rule, notices = _rule(date(2028, 1, 1))
    assert rule is RuleId.R2027_SPOT
    assert LegalNotice.NO_SMART_METER_AFTER_TRANSITION in notices


def test_forced_and_custom_rules() -> None:
    assert _rule(date(2027, 1, 1), forced_rule=ForcedRule.RMP)[0] is (RuleId.FORCED_RMP)
    assert _rule(date(2026, 1, 1), forced_rule=ForcedRule.SPOT)[0] is (
        RuleId.FORCED_SPOT
    )
    assert _rule(date(2026, 1, 1), billing_mode=BillingMode.CUSTOM_FIXED)[0] is (
        RuleId.CUSTOM_FIXED
    )
    assert _rule(date(2026, 1, 1), billing_mode=BillingMode.CUSTOM_ENTITY)[0] is (
        RuleId.CUSTOM_ENTITY
    )


def test_large_plant_notice() -> None:
    _, notices = _rule(date(2026, 1, 1), capacity_kwp=Decimal(200))
    assert LegalNotice.LARGE_PLANT_NO_MINIMUM in notices


def test_history_lookup_and_roundtrip() -> None:
    first = ConfigSnapshot(date(2026, 1, 1), capacity_kwp=Decimal(25))
    second = ConfigSnapshot(
        date(2026, 5, 15), capacity_kwp=Decimal(40), smart_meter_since=date(2026, 5, 1)
    )
    history = ConfigHistory.of([second, first])
    assert history.at(date(2025, 6, 1)) is first
    assert history.at(date(2026, 5, 14)) is first
    assert history.at(date(2026, 5, 15)) is second
    assert ConfigSnapshot.from_dict(second.as_dict()) == second
    replaced = history.with_snapshot(
        ConfigSnapshot(date(2026, 5, 15), capacity_kwp=Decimal(50))
    )
    assert replaced.at(date(2026, 6, 1)).capacity_kwp == Decimal(50)
    with pytest.raises(ValueError, match="same valid_from"):
        ConfigHistory.of([first, first])
    with pytest.raises(ValueError, match="At least one"):
        ConfigHistory.of([])
    with pytest.raises(ValueError, match="valid_from"):
        ConfigSnapshot.from_dict({})
