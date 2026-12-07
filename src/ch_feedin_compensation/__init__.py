"""Swiss feed-in compensation (Einspeisevergütung) client library."""

from .backfill import RewritePlan, StatRow, find_inconsistency, plan_rewrite
from .calculator import (
    CompensationCalculator,
    HourEnergy,
    HourResult,
    HourWarning,
    PriceData,
    PriceStatus,
    QuarterSummary,
    summarize,
)
from .const import SWISS_TZ, Technology
from .exceptions import (
    FeedinError,
    NoDataError,
    SourceAuthenticationError,
    SourceFormatError,
    SourceUnavailableError,
)
from .models import (
    BillingMode,
    ConfigHistory,
    ConfigSnapshot,
    ForcedRule,
    FxRate,
    NegativeSpotHandling,
    ProvisionalDifference,
    ProvisionalPrice,
    ReferencePrice,
    SpotPrice,
)
from .rules import (
    RULES,
    LegalNotice,
    RuleDecision,
    RuleId,
    effective_minimum_chf_kwh,
    minimum_rp,
    select_rule,
)
from .timeutil import Quarter

__version__ = "0.1.0a1"

__all__ = [
    "RULES",
    "SWISS_TZ",
    "BillingMode",
    "CompensationCalculator",
    "ConfigHistory",
    "ConfigSnapshot",
    "FeedinError",
    "ForcedRule",
    "FxRate",
    "HourEnergy",
    "HourResult",
    "HourWarning",
    "LegalNotice",
    "NegativeSpotHandling",
    "NoDataError",
    "PriceData",
    "PriceStatus",
    "ProvisionalDifference",
    "ProvisionalPrice",
    "Quarter",
    "QuarterSummary",
    "ReferencePrice",
    "RewritePlan",
    "RuleDecision",
    "RuleId",
    "SourceAuthenticationError",
    "SourceFormatError",
    "SourceUnavailableError",
    "SpotPrice",
    "StatRow",
    "Technology",
    "effective_minimum_chf_kwh",
    "find_inconsistency",
    "minimum_rp",
    "plan_rewrite",
    "select_rule",
    "summarize",
]
