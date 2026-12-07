from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from ch_feedin_compensation import (
    BillingMode,
    CompensationCalculator,
    ConfigHistory,
    ConfigSnapshot,
    ForcedRule,
    FxRate,
    HourEnergy,
    HourWarning,
    NegativeSpotHandling,
    PriceData,
    PriceStatus,
    ProvisionalDifference,
    ProvisionalPrice,
    Quarter,
    RuleId,
    SpotPrice,
    Technology,
    summarize,
)
from ch_feedin_compensation.const import SWISS_TZ
from ch_feedin_compensation.sources import FxTable, parse_quarterly_csv

H = timedelta(hours=1)


def pv_profile(quarter: Quarter, peak_kwh: float = 7.0) -> list[HourEnergy]:
    """Synthetic PV feed-in: sine between 06:00 and 20:00 local time."""
    hours = []
    for start in quarter.hours():
        local = start.astimezone(SWISS_TZ)
        x = (local.hour - 6) / 14
        value = peak_kwh * math.sin(math.pi * x) if 0 < x < 1 else 0.0
        hours.append(HourEnergy(start, Decimal(str(round(value, 3)))))
    return hours


def history(**kwargs: object) -> ConfigHistory:
    return ConfigHistory.of([ConfigSnapshot(date(2020, 1, 1), **kwargs)])  # type: ignore[arg-type]


@pytest.fixture
def prices(rmp_csv: str) -> PriceData:
    return PriceData(rmp=parse_quarterly_csv(rmp_csv))


def test_success_criterion_q2_2026(prices: PriceData) -> None:
    """Σ(E_h × max(RMP_Q2, Min)) within 0.01 CHF (FSD chapter 8)."""
    hours = pv_profile(Quarter(2026, 2))
    results = CompensationCalculator(history(), prices).calculate(hours)
    total = sum((r.compensation_chf for r in results), Decimal(0))
    energy = sum(float(h.kwh) for h in hours)
    expected = energy * max(38.96 / 1000, 0.06)
    assert abs(float(total) - expected) <= 0.01
    assert {r.status for r in results} == {PriceStatus.FINAL}
    assert {r.rule for r in results} == {RuleId.R2026}
    summary = summarize(results)
    assert len(summary) == 1
    assert summary[0].status is PriceStatus.FINAL
    assert summary[0].rmp_chf_kwh == Decimal("0.03896")
    assert summary[0].hours == 91 * 24


def test_q3_2026_rmp_above_minimum(prices: PriceData) -> None:
    hours = [HourEnergy(Quarter(2026, 3).start + 12 * H, Decimal(1400))]
    result = CompensationCalculator(history(), prices).calculate(hours)[0]
    assert result.compensation_chf == Decimal("119.5600")
    assert result.unit_price_chf_kwh == Decimal("0.0854")


def test_provisional_variants(prices: PriceData) -> None:
    hour = [HourEnergy(Quarter(2026, 4).start + 12 * H, Decimal(100))]
    result = CompensationCalculator(history(), prices).calculate(hour)[0]
    assert result.status is PriceStatus.PROVISIONAL
    assert result.compensation_chf == Decimal("6.00")

    last = CompensationCalculator(
        history(provisional_price=ProvisionalPrice.LAST_RMP), prices
    ).calculate(hour)[0]
    assert last.unit_price_chf_kwh == Decimal("0.0854")  # Q3 RMP

    fixed = CompensationCalculator(
        history(
            provisional_price=ProvisionalPrice.FIXED,
            provisional_fixed_chf_kwh=Decimal("0.05"),
        ),
        prices,
    ).calculate(hour)[0]
    assert fixed.unit_price_chf_kwh == Decimal("0.05")

    fixed_missing = CompensationCalculator(
        history(provisional_price=ProvisionalPrice.FIXED), prices
    ).calculate(hour)[0]
    assert fixed_missing.unit_price_chf_kwh == Decimal("0.06")

    no_rmp = CompensationCalculator(
        history(provisional_price=ProvisionalPrice.LAST_RMP), PriceData()
    ).calculate(hour)[0]
    assert no_rmp.unit_price_chf_kwh == Decimal("0.06")


def test_config_change_within_quarter(prices: PriceData) -> None:
    hist = ConfigHistory.of(
        [
            ConfigSnapshot(date(2020, 1, 1), capacity_kwp=Decimal(25)),
            ConfigSnapshot(date(2026, 5, 15), capacity_kwp=Decimal(40)),
        ]
    )
    before = HourEnergy(datetime(2026, 5, 14, 10, tzinfo=UTC), Decimal(10))
    after = HourEnergy(datetime(2026, 5, 15, 10, tzinfo=UTC), Decimal(10))
    results = CompensationCalculator(hist, prices).calculate([after, before])
    assert results[0].start == before.start
    assert results[0].minimum_chf_kwh == Decimal("0.06")
    assert results[1].minimum_chf_kwh == Decimal("0.045")
    assert results[1].unit_price_chf_kwh == Decimal("0.045")


def test_negative_energy_and_no_rule(prices: PriceData) -> None:
    hours = [
        HourEnergy(datetime(2026, 5, 1, 10, tzinfo=UTC), Decimal(-3)),
        HourEnergy(datetime(2025, 5, 1, 10, tzinfo=UTC), Decimal(5)),
    ]
    results = CompensationCalculator(history(), prices).calculate(hours)
    assert results[0].status is PriceStatus.NO_RULE
    assert results[0].compensation_chf == 0
    assert HourWarning.NEGATIVE_ENERGY in results[1].warnings
    assert results[1].compensation_chf == 0
    assert summarize(results)[0].status is PriceStatus.NO_RULE


def test_custom_modes() -> None:
    start = datetime(2026, 5, 1, 10, tzinfo=UTC)
    fixed = CompensationCalculator(
        history(
            billing_mode=BillingMode.CUSTOM_FIXED,
            fixed_price_chf_kwh=Decimal("0.10"),
            vat_rate_percent=Decimal("8.1"),
        ),
        PriceData(),
    ).calculate([HourEnergy(start, Decimal(5))])[0]
    assert fixed.compensation_chf == Decimal("0.5405")
    entity_history = history(billing_mode=BillingMode.CUSTOM_ENTITY)
    entity = CompensationCalculator(
        entity_history, PriceData(custom_prices={start: Decimal("0.12")})
    ).calculate([HourEnergy(start, Decimal(1)), HourEnergy(start + H, Decimal(1))])
    assert entity[0].compensation_chf == Decimal("0.12")
    assert entity[1].status is PriceStatus.PENDING


def test_surcharge_and_vat(prices: PriceData) -> None:
    hour = [HourEnergy(Quarter(2026, 2).start + 12 * H, Decimal(10))]
    result = CompensationCalculator(
        history(surcharge_rp=Decimal(1), vat_rate_percent=Decimal("8.1")), prices
    ).calculate(hour)[0]
    assert result.compensation_chf == Decimal("10") * Decimal("0.07") * Decimal("1.081")


# -- Spot regime ----------------------------------------------------------

DAY = datetime(2027, 1, 5, 11, tzinfo=UTC)  # Tuesday, 12:00 local


def spot_prices(
    start: datetime, values: list[str], minutes: int = 60
) -> dict[datetime, SpotPrice]:
    step = timedelta(minutes=minutes)
    return {
        start + i * step: SpotPrice(start + i * step, minutes, Decimal(v))
        for i, v in enumerate(values)
    }


def spot_history(**kwargs: object) -> ConfigHistory:
    return history(smart_meter_since=date(2025, 1, 1), **kwargs)


def fx(day: date = date(2027, 1, 5), value: str = "0.94") -> FxTable:
    return FxTable([FxRate(day, Decimal(value), "SNB")])


def test_spot_with_final_difference() -> None:
    rmp = parse_quarterly_csv("Year,Period,Days,Price_pv_CHF_MWh\n2027,Q1,90,40\n")
    data = PriceData(rmp=rmp, spot=spot_prices(DAY, ["80"]), fx=fx())
    result = CompensationCalculator(spot_history(), data).calculate(
        [HourEnergy(DAY, Decimal(2))]
    )[0]
    assert result.rule is RuleId.R2027_SPOT
    assert result.status is PriceStatus.FINAL
    assert result.spot_chf_kwh == Decimal("0.0752")
    assert result.difference_chf_kwh == Decimal("0.02")
    assert result.compensation_chf == Decimal("0.1904")
    assert result.fx_source == "SNB"


def test_spot_rmp_above_minimum_no_difference() -> None:
    rmp = parse_quarterly_csv("Year,Period,Days,Price_pv_CHF_MWh\n2027,Q1,90,70\n")
    data = PriceData(rmp=rmp, spot=spot_prices(DAY, ["80"]), fx=fx())
    result = CompensationCalculator(spot_history(), data).calculate(
        [HourEnergy(DAY, Decimal(2))]
    )[0]
    assert result.difference_chf_kwh == 0
    assert result.compensation_chf == Decimal("0.1504")


def test_spot_estimated_difference_weighted_by_feed_in() -> None:
    data = PriceData(spot=spot_prices(DAY, ["20", "100"]), fx=fx(value="1"))
    hours = [HourEnergy(DAY, Decimal(3)), HourEnergy(DAY + H, Decimal(1))]
    results = CompensationCalculator(spot_history(), data).calculate(hours)
    # estimate = (3*0.02 + 1*0.10) / 4 = 0.04 -> difference 0.02
    assert {r.status for r in results} == {PriceStatus.ESTIMATED}
    assert results[0].difference_chf_kwh == Decimal("0.02")
    zero = CompensationCalculator(
        spot_history(provisional_difference=ProvisionalDifference.ZERO), data
    ).calculate(hours)
    assert zero[0].difference_chf_kwh == 0
    assert zero[0].status is PriceStatus.PROVISIONAL


def test_spot_estimate_without_energy_uses_plain_mean() -> None:
    data = PriceData(spot=spot_prices(DAY, ["20", "60"]), fx=fx(value="1"))
    hours = [HourEnergy(DAY, Decimal(0)), HourEnergy(DAY + H, Decimal(0))]
    results = CompensationCalculator(spot_history(), data).calculate(hours)
    assert results[0].difference_chf_kwh == Decimal("0.02")


def test_spot_estimate_override() -> None:
    data = PriceData(
        spot=spot_prices(DAY, ["20"]),
        fx=fx(value="1"),
        rmp_estimates={(Quarter(2027, 1), Technology.PHOTOVOLTAIC): Decimal("0.05")},
    )
    result = CompensationCalculator(spot_history(), data).calculate(
        [HourEnergy(DAY, Decimal(1))]
    )[0]
    assert result.difference_chf_kwh == Decimal("0.01")


def test_negative_spot_handling() -> None:
    data = PriceData(spot=spot_prices(DAY, ["-50"]), fx=fx(value="1"))
    hour = [HourEnergy(DAY, Decimal(10))]
    kwargs = {"provisional_difference": ProvisionalDifference.ZERO}
    passed = CompensationCalculator(spot_history(**kwargs), data).calculate(hour)[0]
    assert passed.compensation_chf == Decimal("-0.5")
    floored = CompensationCalculator(
        spot_history(negative_spot=NegativeSpotHandling.FLOOR_ZERO, **kwargs), data
    ).calculate(hour)[0]
    assert floored.compensation_chf == 0


def test_quarter_hour_weighting_and_approximation() -> None:
    data = PriceData(
        spot=spot_prices(DAY, ["0", "100", "100", "0"], minutes=15), fx=fx(value="1")
    )
    kwargs = {"provisional_difference": ProvisionalDifference.ZERO}
    exact = HourEnergy(
        DAY, Decimal(2), (Decimal(0), Decimal(1), Decimal(1), Decimal(0))
    )
    result = CompensationCalculator(spot_history(**kwargs), data).calculate([exact])[0]
    assert result.compensation_chf == Decimal("0.2")
    assert HourWarning.HOURLY_APPROXIMATION not in result.warnings

    approx = CompensationCalculator(spot_history(**kwargs), data).calculate(
        [HourEnergy(DAY, Decimal(2))]
    )[0]
    assert approx.compensation_chf == Decimal("0.1")
    assert HourWarning.HOURLY_APPROXIMATION in approx.warnings


def test_spot_pending_and_fx_warnings() -> None:
    hour = [HourEnergy(DAY, Decimal(1))]
    no_fx = CompensationCalculator(
        spot_history(), PriceData(spot=spot_prices(DAY, ["50"]))
    ).calculate(hour)[0]
    assert no_fx.status is PriceStatus.PENDING
    no_spot = CompensationCalculator(spot_history(), PriceData(fx=fx())).calculate(
        hour
    )[0]
    assert no_spot.status is PriceStatus.PENDING
    assert no_spot.fx_chf_per_eur == Decimal("0.94")
    partial = CompensationCalculator(
        spot_history(),
        PriceData(spot=spot_prices(DAY, ["1", "2"], minutes=15), fx=fx()),
    ).calculate(hour)[0]
    assert partial.status is PriceStatus.PENDING

    rmp = parse_quarterly_csv("Year,Period,Days,Price_pv_CHF_MWh\n2027,Q1,90,40\n")
    stale = FxTable([FxRate(date(2027, 1, 4), Decimal("0.94"), "ECB")])
    result = CompensationCalculator(
        spot_history(), PriceData(rmp=rmp, spot=spot_prices(DAY, ["50"]), fx=stale)
    ).calculate(hour)[0]
    assert HourWarning.FX_SUBSTITUTE in result.warnings
    assert HourWarning.FX_PROVISIONAL in result.warnings
    assert result.status is PriceStatus.PROVISIONAL


def test_transition_rule_2027(prices: PriceData) -> None:
    hour = [HourEnergy(DAY, Decimal(10))]
    result = CompensationCalculator(history(), prices).calculate(hour)[0]
    assert result.rule is RuleId.R2027_TRANS
    assert result.compensation_chf == Decimal("0.60")


def test_forced_rmp_in_2027(prices: PriceData) -> None:
    hour = [HourEnergy(DAY, Decimal(10))]
    result = CompensationCalculator(
        spot_history(forced_rule=ForcedRule.RMP), prices
    ).calculate(hour)[0]
    assert result.rule is RuleId.FORCED_RMP


def test_rule_change_across_year_boundary(rmp_csv: str) -> None:
    rmp = parse_quarterly_csv(rmp_csv + "2027,Q1,90,1,40,1,1,1,1,1,1\n")
    data = PriceData(
        rmp=rmp,
        spot=spot_prices(datetime(2026, 12, 31, 22, tzinfo=UTC), ["100", "100"]),
        fx=fx(day=date(2026, 12, 31), value="1"),
    )
    hours = [
        HourEnergy(datetime(2026, 12, 31, 22, tzinfo=UTC), Decimal(1)),  # 23:00 local
        HourEnergy(datetime(2026, 12, 31, 23, tzinfo=UTC), Decimal(1)),  # 00:00 2027
    ]
    results = CompensationCalculator(spot_history(), data).calculate(hours)
    assert results[0].rule is RuleId.R2026
    assert results[0].status is PriceStatus.PROVISIONAL  # Q4/2026 not published
    assert results[1].rule is RuleId.R2027_SPOT
    assert results[1].quarter == Quarter(2027, 1)
    assert results[1].compensation_chf == Decimal("0.1") + Decimal("0.02")


def test_hour_energy_validation() -> None:
    with pytest.raises(ValueError, match="full hour"):
        HourEnergy(datetime(2026, 1, 1, 10, 30, tzinfo=UTC), Decimal(1))
