"""Constants for the Swiss feed-in compensation library."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from zoneinfo import ZoneInfo

SWISS_TZ = ZoneInfo("Europe/Zurich")
"""Time zone in which quarters and calendar days are defined."""


class Technology(StrEnum):
    """Generation technology with a published reference market price."""

    PHOTOVOLTAIC = "photovoltaic"
    HYDRO = "hydro"
    WIND = "wind"
    BIOMASS = "biomass"


# Column prefix used by the BFE reference market price CSV per technology.
BFE_CSV_TECHNOLOGY: dict[Technology, str] = {
    Technology.PHOTOVOLTAIC: "pv",
    Technology.HYDRO: "wasserkraft",
    Technology.WIND: "windenergie",
    Technology.BIOMASS: "biomasse",
}

BFE_QUARTERLY_CSV_URL = "https://www.bfe-ogd.ch/ogd60_rmp_quartalspreise.csv"
BFE_MONTHLY_CSV_URL = "https://www.bfe-ogd.ch/ogd60_rmp_monatspreise.csv"
CKAN_PACKAGE_URL = (
    "https://ckan.opendata.swiss/api/3/action/package_show"
    "?id=referenz-marktpreise-gemass-art-15-enfv"
)
CKAN_QUARTERLY_RESOURCE_IDENTIFIER = "BFE-B-0071"

ENTSOE_URL = "https://web-api.tp.entsoe.eu/api"
ENTSOE_DOMAIN_CH = "10YCH-SWISSGRIDZ"
ENERGY_CHARTS_URL = "https://api.energy-charts.info/price"
ENERGY_CHARTS_LICENSE = "CC BY 4.0, Energy-Charts (Fraunhofer ISE)"
SNB_RSS_URL = "https://www.snb.ch/public/rss/de/exchangeRates"
ECB_FX_URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.CHF.EUR.SP00.A"

# Legal milestones (local dates in Europe/Zurich).
HARMONISED_PRICE_START = date(2026, 1, 1)
SPOT_REGIME_START = date(2027, 1, 1)
TRANSITION_END = date(2028, 1, 1)  # exclusive, Art. 80c EnV

# Plant size limits.
MINIMUM_COMPENSATION_LIMIT_KW = 150
PV_SMALL_LIMIT_KW = 30
MAX_PURCHASE_OBLIGATION_KW = 3000  # Art. 15 Abs. 2 EnG

DEFAULT_VAT_RATE_PERCENT = "8.1"
