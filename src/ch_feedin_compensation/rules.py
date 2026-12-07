"""Time-versioned legal rules for the Swiss harmonised feed-in compensation.

Sources (verified against the legal texts, see FSD chapter 2.7):

* Art. 15 Abs. 1, 1bis EnG (version 2026 and 2027)
* Art. 12 Abs. 1, 1bis EnV (version 2026); Art. 12 Abs. 1, 2 and 12a EnV (2027)
* Art. 80c EnV (transition for existing plants without smart meter, 2027)
* Art. 15 EnFV (reference market price)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from .const import (
    HARMONISED_PRICE_START,
    MINIMUM_COMPENSATION_LIMIT_KW,
    PV_SMALL_LIMIT_KW,
    SPOT_REGIME_START,
    TRANSITION_END,
    Technology,
)
from .models import BillingMode, ConfigSnapshot, ForcedRule


class RuleId(StrEnum):
    """Identifier of a compensation rule."""

    NONE = "none"
    R2026 = "r2026"
    R2027_TRANS = "r2027_trans"
    R2027_SPOT = "r2027_spot"
    FORCED_RMP = "forced_rmp"
    FORCED_SPOT = "forced_spot"
    CUSTOM_FIXED = "custom_fixed"
    CUSTOM_ENTITY = "custom_entity"

    @property
    def uses_spot(self) -> bool:
        """Return whether the rule pays the spot price plus difference amount."""
        return self in (RuleId.R2027_SPOT, RuleId.FORCED_SPOT)

    @property
    def uses_quarterly_rmp(self) -> bool:
        """Return whether the rule pays max(RMP, minimum) per quarter."""
        return self in (RuleId.R2026, RuleId.R2027_TRANS, RuleId.FORCED_RMP)


class LegalNotice(StrEnum):
    """Legal remarks attached to a rule decision (see FSD ABW-3, ABW-11)."""

    NEW_PLANT_WITHOUT_SMART_METER = "new_plant_without_smart_meter"
    NO_SMART_METER_AFTER_TRANSITION = "no_smart_meter_after_transition"
    LARGE_PLANT_NO_MINIMUM = "large_plant_no_minimum"


@dataclass(frozen=True, slots=True)
class RuleInfo:
    """Static information about a rule."""

    rule: RuleId
    legal_basis: str
    valid_from: date | None
    valid_until: date | None  # exclusive


RULES: dict[RuleId, RuleInfo] = {
    RuleId.NONE: RuleInfo(RuleId.NONE, "-", None, HARMONISED_PRICE_START),
    RuleId.R2026: RuleInfo(
        RuleId.R2026,
        "Art. 15 Abs. 1bis EnG (2026); Art. 12 Abs. 1, 1bis EnV (2026); "
        "Art. 15 Abs. 1, 3 EnFV",
        HARMONISED_PRICE_START,
        SPOT_REGIME_START,
    ),
    RuleId.R2027_TRANS: RuleInfo(
        RuleId.R2027_TRANS,
        "Art. 80c EnV (2027) i.V.m. Art. 12 Abs. 1, 1bis EnV (2026)",
        SPOT_REGIME_START,
        TRANSITION_END,
    ),
    RuleId.R2027_SPOT: RuleInfo(
        RuleId.R2027_SPOT,
        "Art. 15 Abs. 1bis EnG (2027); Art. 12 Abs. 1, 2, Art. 12a EnV (2027)",
        SPOT_REGIME_START,
        None,
    ),
    RuleId.FORCED_RMP: RuleInfo(
        RuleId.FORCED_RMP, "Expert option: quarterly RMP with minimum", None, None
    ),
    RuleId.FORCED_SPOT: RuleInfo(
        RuleId.FORCED_SPOT, "Expert option: spot price with difference", None, None
    ),
    RuleId.CUSTOM_FIXED: RuleInfo(
        RuleId.CUSTOM_FIXED, "Art. 15 Abs. 1 EnG (agreement)", None, None
    ),
    RuleId.CUSTOM_ENTITY: RuleInfo(
        RuleId.CUSTOM_ENTITY, "Art. 15 Abs. 1 EnG (agreement)", None, None
    ),
}


@dataclass(frozen=True, slots=True)
class RuleDecision:
    """Rule applicable to a local day for a configuration."""

    rule: RuleId
    notices: tuple[LegalNotice, ...] = ()


def minimum_rp(
    technology: Technology, capacity_kwp: Decimal, self_consumption: bool
) -> Decimal:
    """Return the statutory minimum compensation in Rp./kWh.

    The values are identical in Art. 12 Abs. 1bis EnV (2026) and Art. 12a EnV
    (2027):

    * PV < 30 kW: 6 Rp.
    * PV >= 30 kW with self-consumption: 6 Rp. for the share below 30 kW,
      0 Rp. above, i.e. 180 / P Rp.
    * PV >= 30 kW without self-consumption: 6.2 Rp.
    * Hydro < 150 kW: 12 Rp.
    * Any plant >= 150 kW and wind, biomass: no minimum (0).
    """
    if capacity_kwp <= 0:
        raise ValueError("Capacity must be positive")
    if capacity_kwp >= MINIMUM_COMPENSATION_LIMIT_KW:
        return Decimal(0)
    if technology is Technology.PHOTOVOLTAIC:
        if capacity_kwp < PV_SMALL_LIMIT_KW:
            return Decimal(6)
        if self_consumption:
            return Decimal(6) * Decimal(PV_SMALL_LIMIT_KW) / capacity_kwp
        return Decimal("6.2")
    if technology is Technology.HYDRO:
        return Decimal(12)
    return Decimal(0)


def effective_minimum_chf_kwh(config: ConfigSnapshot) -> Decimal:
    """Return the minimum in CHF/kWh, honouring a manual override."""
    if config.minimum_override_rp is not None:
        return config.minimum_override_rp / Decimal(100)
    rp = minimum_rp(config.technology, config.capacity_kwp, config.self_consumption)
    return rp / Decimal(100)


def select_rule(day: date, config: ConfigSnapshot) -> RuleDecision:
    """Select the rule for a local calendar day."""
    if config.billing_mode is BillingMode.CUSTOM_FIXED:
        return RuleDecision(RuleId.CUSTOM_FIXED)
    if config.billing_mode is BillingMode.CUSTOM_ENTITY:
        return RuleDecision(RuleId.CUSTOM_ENTITY)

    notices: list[LegalNotice] = []
    if config.capacity_kwp >= MINIMUM_COMPENSATION_LIMIT_KW:
        notices.append(LegalNotice.LARGE_PLANT_NO_MINIMUM)

    if config.forced_rule is ForcedRule.RMP:
        return RuleDecision(RuleId.FORCED_RMP, tuple(notices))
    if config.forced_rule is ForcedRule.SPOT:
        return RuleDecision(RuleId.FORCED_SPOT, tuple(notices))

    if day < HARMONISED_PRICE_START:
        return RuleDecision(RuleId.NONE, tuple(notices))
    if day < SPOT_REGIME_START:
        return RuleDecision(RuleId.R2026, tuple(notices))

    smart_meter = config.has_smart_meter(day)
    existing = config.commissioning_date < SPOT_REGIME_START
    if not smart_meter:
        if day < TRANSITION_END and existing:
            return RuleDecision(RuleId.R2027_TRANS, tuple(notices))
        if day < TRANSITION_END:
            notices.append(LegalNotice.NEW_PLANT_WITHOUT_SMART_METER)
        else:
            notices.append(LegalNotice.NO_SMART_METER_AFTER_TRANSITION)
    return RuleDecision(RuleId.R2027_SPOT, tuple(notices))
