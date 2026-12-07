"""Data models of the Swiss feed-in compensation library."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from .const import Technology
from .timeutil import Quarter, ensure_aware


class BillingMode(StrEnum):
    """How the compensation is determined."""

    LEGAL = "legal"
    """Harmonised price according to Art. 15 EnG, rules chosen automatically."""
    CUSTOM_FIXED = "custom_fixed"
    """Fixed price agreed with the grid operator."""
    CUSTOM_ENTITY = "custom_entity"
    """Price taken from an external hourly price series."""


class ForcedRule(StrEnum):
    """Expert option to override the automatic legal rule selection."""

    AUTO = "auto"
    RMP = "rmp"
    SPOT = "spot"


class ProvisionalPrice(StrEnum):
    """Price used while the quarterly RMP is not yet published."""

    MINIMUM = "minimum"
    LAST_RMP = "last_rmp"
    FIXED = "fixed"


class ProvisionalDifference(StrEnum):
    """Difference amount used in the spot regime before the RMP is published."""

    ESTIMATE = "estimate"
    ZERO = "zero"


class NegativeSpotHandling(StrEnum):
    """Treatment of negative day-ahead prices."""

    PASS_THROUGH = "pass_through"
    FLOOR_ZERO = "floor_zero"


@dataclass(frozen=True, slots=True)
class ReferencePrice:
    """Quarterly reference market price (RMP) of one technology."""

    quarter: Quarter
    technology: Technology
    chf_per_mwh: Decimal
    volume_mwh: Decimal | None = None

    @property
    def chf_per_kwh(self) -> Decimal:
        """Price in CHF/kWh."""
        return self.chf_per_mwh / Decimal(1000)


@dataclass(frozen=True, slots=True)
class SpotPrice:
    """Day-ahead price of one market time unit (15 or 60 minutes)."""

    start: datetime
    minutes: int
    eur_per_mwh: Decimal

    def __post_init__(self) -> None:
        """Validate the timestamp and resolution."""
        ensure_aware(self.start)
        if self.minutes not in (15, 30, 60):
            raise ValueError(f"Unsupported resolution: {self.minutes} min")

    @property
    def end(self) -> datetime:
        """End (exclusive) of the market time unit."""
        return self.start + timedelta(minutes=self.minutes)


@dataclass(frozen=True, slots=True)
class FxRate:
    """Daily EUR/CHF rate (CHF for 1 EUR)."""

    day: date
    chf_per_eur: Decimal
    source: str


@dataclass(frozen=True, slots=True)
class ConfigSnapshot:
    """Plant and billing configuration valid from a local date onwards."""

    valid_from: date
    technology: Technology = Technology.PHOTOVOLTAIC
    capacity_kwp: Decimal = Decimal(10)
    self_consumption: bool = True
    commissioning_date: date = date(2020, 1, 1)
    smart_meter_since: date | None = None
    minimum_override_rp: Decimal | None = None
    billing_mode: BillingMode = BillingMode.LEGAL
    forced_rule: ForcedRule = ForcedRule.AUTO
    fixed_price_chf_kwh: Decimal | None = None
    provisional_price: ProvisionalPrice = ProvisionalPrice.MINIMUM
    provisional_fixed_chf_kwh: Decimal | None = None
    provisional_difference: ProvisionalDifference = ProvisionalDifference.ESTIMATE
    negative_spot: NegativeSpotHandling = NegativeSpotHandling.PASS_THROUGH
    surcharge_rp: Decimal = Decimal(0)
    vat_rate_percent: Decimal | None = None

    def has_smart_meter(self, day: date) -> bool:
        """Return whether an intelligent metering system is installed on a day."""
        return self.smart_meter_since is not None and day >= self.smart_meter_since

    def as_dict(self) -> dict[str, Any]:
        """Serialise to JSON-compatible primitives."""
        result: dict[str, Any] = {}
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if isinstance(value, date):
                result[name] = value.isoformat()
            elif isinstance(value, Decimal):
                result[name] = str(value)
            elif isinstance(value, StrEnum):
                result[name] = value.value
            else:
                result[name] = value
        return result

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ConfigSnapshot:
        """Deserialise from :meth:`as_dict` output; unknown keys are ignored."""

        def _date(key: str) -> date | None:
            value = data.get(key)
            return date.fromisoformat(value) if value else None

        def _dec(key: str) -> Decimal | None:
            value = data.get(key)
            return None if value is None or value == "" else Decimal(str(value))

        defaults = cls(valid_from=date(2000, 1, 1))
        valid_from = _date("valid_from")
        if valid_from is None:
            raise ValueError("valid_from is required")
        return cls(
            valid_from=valid_from,
            technology=Technology(data.get("technology", defaults.technology)),
            capacity_kwp=_dec("capacity_kwp") or defaults.capacity_kwp,
            self_consumption=bool(
                data.get("self_consumption", defaults.self_consumption)
            ),
            commissioning_date=_date("commissioning_date")
            or defaults.commissioning_date,
            smart_meter_since=_date("smart_meter_since"),
            minimum_override_rp=_dec("minimum_override_rp"),
            billing_mode=BillingMode(data.get("billing_mode", defaults.billing_mode)),
            forced_rule=ForcedRule(data.get("forced_rule", defaults.forced_rule)),
            fixed_price_chf_kwh=_dec("fixed_price_chf_kwh"),
            provisional_price=ProvisionalPrice(
                data.get("provisional_price", defaults.provisional_price)
            ),
            provisional_fixed_chf_kwh=_dec("provisional_fixed_chf_kwh"),
            provisional_difference=ProvisionalDifference(
                data.get("provisional_difference", defaults.provisional_difference)
            ),
            negative_spot=NegativeSpotHandling(
                data.get("negative_spot", defaults.negative_spot)
            ),
            surcharge_rp=_dec("surcharge_rp") or Decimal(0),
            vat_rate_percent=_dec("vat_rate_percent"),
        )


@dataclass(frozen=True, slots=True)
class ConfigHistory:
    """Time-versioned configuration; each snapshot is valid from its date."""

    snapshots: tuple[ConfigSnapshot, ...]
    _days: tuple[date, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Sort snapshots and build the lookup index."""
        if not self.snapshots:
            raise ValueError("At least one configuration snapshot is required")
        ordered = tuple(sorted(self.snapshots, key=lambda s: s.valid_from))
        days = tuple(s.valid_from for s in ordered)
        if len(set(days)) != len(days):
            raise ValueError("Two snapshots share the same valid_from date")
        object.__setattr__(self, "snapshots", ordered)
        object.__setattr__(self, "_days", days)

    @classmethod
    def of(cls, snapshots: Iterable[ConfigSnapshot]) -> ConfigHistory:
        """Build a history from any iterable of snapshots."""
        return cls(tuple(snapshots))

    def at(self, day: date) -> ConfigSnapshot:
        """Return the snapshot valid on a local day.

        Days before the first snapshot use the first snapshot.
        """
        index = bisect_right(self._days, day) - 1
        return self.snapshots[max(index, 0)]

    def with_snapshot(self, snapshot: ConfigSnapshot) -> ConfigHistory:
        """Return a new history where ``snapshot`` replaces one of the same day."""
        others = [s for s in self.snapshots if s.valid_from != snapshot.valid_from]
        return ConfigHistory.of([*others, snapshot])
