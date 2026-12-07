"""Data sources: reference market prices, spot prices, exchange rates."""

from .fx import (
    EcbFxClient,
    FallbackFxSource,
    FxSource,
    FxTable,
    SnbRssFxClient,
    parse_ecb_csv,
    parse_snb_rss,
)
from .rmp import BfeReferencePriceClient, RmpFetchResult, RmpTable, parse_quarterly_csv
from .spot import (
    EnergyChartsClient,
    EntsoeClient,
    FallbackSpotSource,
    SpotPriceSource,
    parse_energy_charts,
    parse_entsoe_document,
)

__all__ = [
    "BfeReferencePriceClient",
    "EcbFxClient",
    "EnergyChartsClient",
    "EntsoeClient",
    "FallbackFxSource",
    "FallbackSpotSource",
    "FxSource",
    "FxTable",
    "RmpFetchResult",
    "RmpTable",
    "SnbRssFxClient",
    "SpotPriceSource",
    "parse_ecb_csv",
    "parse_energy_charts",
    "parse_entsoe_document",
    "parse_quarterly_csv",
    "parse_snb_rss",
]
