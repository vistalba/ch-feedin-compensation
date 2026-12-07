"""Hourly feed-in compensation according to the time-versioned rules."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from .const import Technology
from .models import (
    ConfigHistory,
    ConfigSnapshot,
    NegativeSpotHandling,
    ProvisionalDifference,
    ProvisionalPrice,
    SpotPrice,
)
from .rules import (
    LegalNotice,
    RuleDecision,
    RuleId,
    effective_minimum_chf_kwh,
    select_rule,
)
from .sources.fx import SOURCE_SNB, FxTable
from .sources.rmp import RmpTable
from .timeutil import HOUR, Quarter, ensure_aware, local_date

ZERO = Decimal(0)
THOUSAND = Decimal(1000)
HUNDRED = Decimal(100)


class PriceStatus(StrEnum):
    """Quality of the price used for an hour."""

    FINAL = "final"
    PROVISIONAL = "provisional"
    ESTIMATED = "estimated"
    PENDING = "pending"
    """Required data (spot price, exchange rate, custom price) is missing."""
    NO_RULE = "no_rule"


class HourWarning(StrEnum):
    """Non-fatal remarks on an hour."""

    NEGATIVE_ENERGY = "negative_energy"
    HOURLY_APPROXIMATION = "hourly_approximation"
    FX_PROVISIONAL = "fx_provisional"
    FX_SUBSTITUTE = "fx_substitute"


@dataclass(frozen=True, slots=True)
class HourEnergy:
    """Energy fed in during one UTC hour.

    ``quarter_kwh`` optionally holds the four quarter-hour values (from
    short-term statistics) for exact 15 minute spot pricing.
    """

    start: datetime
    kwh: Decimal
    quarter_kwh: tuple[Decimal, Decimal, Decimal, Decimal] | None = None

    def __post_init__(self) -> None:
        """Validate the timestamp."""
        ensure_aware(self.start)
        if self.start.minute or self.start.second or self.start.microsecond:
            raise ValueError("Hour start must be a full hour")


@dataclass(slots=True)
class PriceData:
    """All price inputs needed for a calculation."""

    rmp: RmpTable = field(default_factory=dict)
    spot: Mapping[datetime, SpotPrice] = field(default_factory=dict)
    fx: FxTable = field(default_factory=lambda: FxTable([]))
    custom_prices: Mapping[datetime, Decimal] = field(default_factory=dict)
    """Hourly custom price in CHF/kWh keyed by UTC hour start."""
    rmp_estimates: Mapping[tuple[Quarter, Technology], Decimal] = field(
        default_factory=dict
    )
    """Optional externally computed RMP estimates in CHF/kWh."""

    @staticmethod
    def index_spot(prices: Iterable[SpotPrice]) -> dict[datetime, SpotPrice]:
        """Index spot prices by start time."""
        return {p.start: p for p in prices}


@dataclass(frozen=True, slots=True)
class HourResult:
    """Compensation of one hour with its price components (CHF/kWh)."""

    start: datetime
    quarter: Quarter
    energy_kwh: Decimal
    compensation_chf: Decimal
    rule: RuleId
    status: PriceStatus
    unit_price_chf_kwh: Decimal | None
    minimum_chf_kwh: Decimal
    rmp_chf_kwh: Decimal | None = None
    spot_chf_kwh: Decimal | None = None
    difference_chf_kwh: Decimal | None = None
    fx_chf_per_eur: Decimal | None = None
    fx_source: str | None = None
    notices: tuple[LegalNotice, ...] = ()
    warnings: tuple[HourWarning, ...] = ()


@dataclass(slots=True)
class QuarterSummary:
    """Aggregated results of one quarter."""

    quarter: Quarter
    energy_kwh: Decimal = ZERO
    compensation_chf: Decimal = ZERO
    hours: int = 0
    rules: set[RuleId] = field(default_factory=set)
    statuses: set[PriceStatus] = field(default_factory=set)
    rmp_chf_kwh: Decimal | None = None

    @property
    def status(self) -> PriceStatus:
        """Worst status of the quarter."""
        for status in (
            PriceStatus.PENDING,
            PriceStatus.ESTIMATED,
            PriceStatus.PROVISIONAL,
            PriceStatus.FINAL,
        ):
            if status in self.statuses:
                return status
        return PriceStatus.NO_RULE


def summarize(results: Iterable[HourResult]) -> list[QuarterSummary]:
    """Aggregate hourly results per quarter."""
    summaries: dict[Quarter, QuarterSummary] = {}
    for result in results:
        summary = summaries.setdefault(result.quarter, QuarterSummary(result.quarter))
        summary.energy_kwh += result.energy_kwh
        summary.compensation_chf += result.compensation_chf
        summary.hours += 1
        summary.rules.add(result.rule)
        summary.statuses.add(result.status)
        if result.rmp_chf_kwh is not None and result.status is PriceStatus.FINAL:
            summary.rmp_chf_kwh = result.rmp_chf_kwh
    return [summaries[q] for q in sorted(summaries)]


@dataclass(slots=True)
class _SpotHour:
    chf_kwh: Decimal | None
    compensation_chf: Decimal | None
    fx: Decimal | None
    fx_source: str | None
    warnings: list[HourWarning]


class CompensationCalculator:
    """Compute hourly compensation for a configuration history."""

    def __init__(self, history: ConfigHistory, prices: PriceData) -> None:
        """Initialise with configuration history and price data."""
        self._history = history
        self._prices = prices

    def calculate(self, hours: Sequence[HourEnergy]) -> list[HourResult]:
        """Calculate all hours.

        In the spot regime, the provisional difference amount of a quarter
        without published RMP is estimated from the hours of that quarter
        contained in ``hours`` (weighted by the own feed-in) unless an
        estimate is supplied in :attr:`PriceData.rmp_estimates`. Pass all
        hours of the quarter to date for a meaningful estimate.
        """
        ordered = sorted(hours, key=lambda h: h.start)
        spot_cache: dict[datetime, _SpotHour] = {}
        plans: list[tuple[HourEnergy, ConfigSnapshot, RuleDecision]] = []
        for hour in ordered:
            day = local_date(hour.start)
            config = self._history.at(day)
            decision = select_rule(day, config)
            plans.append((hour, config, decision))
            if decision.rule.uses_spot:
                spot_cache[hour.start] = self._spot_hour(hour, config)

        estimates = self._estimates(plans, spot_cache)
        return [
            self._calculate_hour(
                hour,
                config,
                decision.rule,
                decision.notices,
                spot_cache.get(hour.start),
                estimates,
            )
            for hour, config, decision in plans
        ]

    # -- spot -------------------------------------------------------------

    def _spot_hour(self, hour: HourEnergy, config: ConfigSnapshot) -> _SpotHour:
        warnings: list[HourWarning] = []
        day = local_date(hour.start)
        fx_rate = self._prices.fx.rate_for(day)
        if fx_rate is None:
            return _SpotHour(None, None, None, None, warnings)
        if fx_rate.source != SOURCE_SNB:
            warnings.append(HourWarning.FX_SUBSTITUTE)
        if fx_rate.day != day and not self._prices.fx.is_final_for(day):
            warnings.append(HourWarning.FX_PROVISIONAL)

        units = self._units_in_hour(hour.start)
        if units is None:
            return _SpotHour(None, None, fx_rate.chf_per_eur, fx_rate.source, warnings)

        floor = config.negative_spot is NegativeSpotHandling.FLOOR_ZERO

        def chf(unit: SpotPrice) -> Decimal:
            value = unit.eur_per_mwh * fx_rate.chf_per_eur / THOUSAND
            return max(value, ZERO) if floor else value

        energy = max(hour.kwh, ZERO)
        if len(units) == 1:
            price = chf(units[0])
            return _SpotHour(
                price, energy * price, fx_rate.chf_per_eur, fx_rate.source, warnings
            )

        unit_prices = [chf(u) for u in units]
        mean = sum(unit_prices, ZERO) / Decimal(len(unit_prices))
        quarters = hour.quarter_kwh
        if len(units) == 4 and quarters is not None:
            q_energy = [max(q, ZERO) for q in quarters]
            q_total = sum(q_energy, ZERO)
            if q_total > ZERO:
                weighted = sum(
                    (e * p for e, p in zip(q_energy, unit_prices, strict=True)), ZERO
                )
                price = weighted / q_total
                return _SpotHour(
                    price, energy * price, fx_rate.chf_per_eur, fx_rate.source, warnings
                )
        warnings.append(HourWarning.HOURLY_APPROXIMATION)
        return _SpotHour(
            mean, energy * mean, fx_rate.chf_per_eur, fx_rate.source, warnings
        )

    def _units_in_hour(self, start: datetime) -> list[SpotPrice] | None:
        spot = self._prices.spot
        if (unit := spot.get(start)) is not None and unit.minutes == 60:
            return [unit]
        units = []
        moment = start
        end = start + HOUR
        while moment < end:
            unit = spot.get(moment)
            if unit is None:
                return None
            units.append(unit)
            moment += timedelta(minutes=unit.minutes)
        return units

    def _estimates(
        self,
        plans: Sequence[tuple[HourEnergy, ConfigSnapshot, RuleDecision]],
        spot_cache: Mapping[datetime, _SpotHour],
    ) -> dict[tuple[Quarter, Technology], Decimal]:
        weighted: dict[tuple[Quarter, Technology], Decimal] = defaultdict(lambda: ZERO)
        energy: dict[tuple[Quarter, Technology], Decimal] = defaultdict(lambda: ZERO)
        plain: dict[tuple[Quarter, Technology], list[Decimal]] = defaultdict(list)
        for hour, config, _decision in plans:
            spot = spot_cache.get(hour.start)
            if spot is None or spot.chf_kwh is None:
                continue
            key = (Quarter.of(hour.start), config.technology)
            kwh = max(hour.kwh, ZERO)
            weighted[key] += kwh * spot.chf_kwh
            energy[key] += kwh
            plain[key].append(spot.chf_kwh)
        result: dict[tuple[Quarter, Technology], Decimal] = {}
        for key, values in plain.items():
            if energy[key] > ZERO:
                result[key] = weighted[key] / energy[key]
            else:
                result[key] = sum(values, ZERO) / Decimal(len(values))
        result.update(self._prices.rmp_estimates)
        return result

    # -- per hour ---------------------------------------------------------

    def _calculate_hour(
        self,
        hour: HourEnergy,
        config: ConfigSnapshot,
        rule: RuleId,
        notices: tuple[LegalNotice, ...],
        spot: _SpotHour | None,
        estimates: Mapping[tuple[Quarter, Technology], Decimal],
    ) -> HourResult:
        quarter = Quarter.of(hour.start)
        warnings: list[HourWarning] = []
        energy = hour.kwh
        if energy < ZERO:
            warnings.append(HourWarning.NEGATIVE_ENERGY)
            energy = ZERO
        minimum = effective_minimum_chf_kwh(config)
        surcharge = config.surcharge_rp / HUNDRED
        vat_factor = (
            ZERO
            if config.vat_rate_percent is None
            else config.vat_rate_percent / HUNDRED
        ) + Decimal(1)

        def result(
            status: PriceStatus,
            unit_price: Decimal | None,
            compensation: Decimal,
            **extra: object,
        ) -> HourResult:
            return HourResult(
                start=hour.start,
                quarter=quarter,
                energy_kwh=energy,
                compensation_chf=compensation,
                rule=rule,
                status=status,
                unit_price_chf_kwh=unit_price,
                minimum_chf_kwh=minimum,
                notices=notices,
                warnings=tuple(warnings),
                **extra,  # type: ignore[arg-type]
            )

        if rule is RuleId.NONE:
            return result(PriceStatus.NO_RULE, None, ZERO)

        if rule is RuleId.CUSTOM_FIXED:
            price = (config.fixed_price_chf_kwh or ZERO) * vat_factor
            return result(PriceStatus.FINAL, price, energy * price)

        if rule is RuleId.CUSTOM_ENTITY:
            custom = self._prices.custom_prices.get(hour.start)
            if custom is None:
                return result(PriceStatus.PENDING, None, ZERO)
            price = custom * vat_factor
            return result(PriceStatus.FINAL, price, energy * price)

        rmp = self._prices.rmp.get((quarter, config.technology))
        rmp_kwh = rmp.chf_per_kwh if rmp is not None else None

        if rule.uses_quarterly_rmp:
            if rmp_kwh is not None:
                base = max(rmp_kwh, minimum)
                status = PriceStatus.FINAL
            else:
                base = self._provisional_base(config, quarter, minimum)
                status = PriceStatus.PROVISIONAL
            price = (base + surcharge) * vat_factor
            return result(status, price, energy * price, rmp_chf_kwh=rmp_kwh)

        # Spot regime: spot price at feed-in time plus quarterly difference.
        if spot is None or spot.chf_kwh is None or spot.compensation_chf is None:
            return result(
                PriceStatus.PENDING,
                None,
                ZERO,
                rmp_chf_kwh=rmp_kwh,
                fx_chf_per_eur=spot.fx if spot else None,
                fx_source=spot.fx_source if spot else None,
            )
        warnings.extend(spot.warnings)
        if rmp_kwh is not None:
            difference = max(ZERO, minimum - rmp_kwh)
            status = PriceStatus.FINAL
        elif config.provisional_difference is ProvisionalDifference.ESTIMATE and (
            (estimate := estimates.get((quarter, config.technology))) is not None
        ):
            difference = max(ZERO, minimum - estimate)
            status = PriceStatus.ESTIMATED
        else:
            difference = ZERO
            status = PriceStatus.PROVISIONAL
        if HourWarning.FX_PROVISIONAL in warnings and status is PriceStatus.FINAL:
            status = PriceStatus.PROVISIONAL
        net = spot.compensation_chf + energy * (difference + surcharge)
        compensation = net * vat_factor
        unit_price = (spot.chf_kwh + difference + surcharge) * vat_factor
        return result(
            status,
            unit_price,
            compensation,
            rmp_chf_kwh=rmp_kwh,
            spot_chf_kwh=spot.chf_kwh,
            difference_chf_kwh=difference,
            fx_chf_per_eur=spot.fx,
            fx_source=spot.fx_source,
        )

    def _provisional_base(
        self, config: ConfigSnapshot, quarter: Quarter, minimum: Decimal
    ) -> Decimal:
        if config.provisional_price is ProvisionalPrice.FIXED:
            if config.provisional_fixed_chf_kwh is not None:
                return config.provisional_fixed_chf_kwh
            return minimum
        if config.provisional_price is ProvisionalPrice.LAST_RMP:
            published = [
                price
                for (q, tech), price in self._prices.rmp.items()
                if tech is config.technology and q < quarter
            ]
            if published:
                latest = max(published, key=lambda p: p.quarter)
                return max(latest.chf_per_kwh, minimum)
        return minimum
