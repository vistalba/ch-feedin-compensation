"""Daily EUR/CHF exchange rates.

Art. 12 Abs. 1 EnV (2027) requires the daily rate of the Swiss National Bank;
on weekends and holidays the rate of the last working day applies.

* Primary: SNB RSS feed «Devisenkurse (Ankauf Zürich 11 Uhr)». It carries the
  last 7 working days only, so callers persist every rate they read.
* Fallback: ECB reference rate EUR/CHF for days without a stored SNB rate
  (e.g. back-fills of periods before the first SNB read). Labelled ``ECB``.
"""

from __future__ import annotations

import csv
import io
import xml.etree.ElementTree as ET
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

import aiohttp

from ..const import ECB_FX_URL, SNB_RSS_URL
from ..exceptions import SourceFormatError, SourceUnavailableError
from ..models import FxRate

SOURCE_SNB = "SNB"
SOURCE_ECB = "ECB"
_CB_NS = "{http://www.cbwiki.net/wiki/index.php/Specification_1.2/}"

TIMEOUT = aiohttp.ClientTimeout(total=30)
MAX_LOOKBACK_DAYS = 10


class FxSource(Protocol):
    """Interface of a daily EUR/CHF rate source."""

    name: str

    async def fetch(self, first: date, last: date) -> list[FxRate]:
        """Return rates for publication days in ``[first, last]``."""


def parse_ecb_csv(text: str) -> list[FxRate]:
    """Parse ECB SDMX ``csvdata`` for series EXR.D.CHF.EUR.SP00.A."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    header = reader.fieldnames or []
    if "TIME_PERIOD" not in header or "OBS_VALUE" not in header:
        raise SourceFormatError(f"Unexpected ECB CSV header: {header[:10]}")
    rates = []
    for row in reader:
        if row.get("CURRENCY", "CHF") != "CHF" or not row.get("OBS_VALUE"):
            continue
        try:
            day = date.fromisoformat(row["TIME_PERIOD"])
            value = Decimal(row["OBS_VALUE"])
        except (ValueError, InvalidOperation) as err:
            raise SourceFormatError(f"Invalid ECB row {row}") from err
        if not Decimal("0.3") < value < Decimal(3):
            raise SourceFormatError(f"Implausible EUR/CHF rate {value}")
        rates.append(FxRate(day, value, SOURCE_ECB))
    return sorted(rates, key=lambda r: r.day)


class EcbFxClient:
    """ECB reference rate EUR/CHF (CHF per 1 EUR)."""

    name = SOURCE_ECB

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialise with a shared aiohttp session."""
        self._session = session

    async def fetch(self, first: date, last: date) -> list[FxRate]:
        """Fetch rates in ``[first, last]``."""
        params = {
            "startPeriod": first.isoformat(),
            "endPeriod": last.isoformat(),
            "format": "csvdata",
        }
        try:
            async with self._session.get(
                ECB_FX_URL, params=params, timeout=TIMEOUT
            ) as resp:
                if resp.status == 404:
                    return []
                if resp.status != 200:
                    raise SourceUnavailableError(f"ECB HTTP {resp.status}")
                text = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SourceUnavailableError(f"ECB request failed: {err}") from err
        if not text.strip():
            return []
        return parse_ecb_csv(text)


def parse_snb_rss(xml_text: str) -> list[FxRate]:
    """Parse the SNB exchange rate RSS feed and return the EUR rates."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise SourceFormatError("SNB RSS is not valid XML") from err
    rates: dict[date, FxRate] = {}
    for rate in root.iter(f"{_CB_NS}exchangeRate"):
        target = rate.findtext(f"{_CB_NS}targetCurrency")
        base = rate.findtext(f"{_CB_NS}baseCurrency")
        if target != "EUR" or base != "CHF":
            continue
        value_text = rate.findtext(f"{_CB_NS}observation/{_CB_NS}value")
        mult_text = rate.findtext(f"{_CB_NS}observation/{_CB_NS}unit_mult") or "1"
        period = rate.findtext(f"{_CB_NS}observationPeriod/{_CB_NS}period")
        if value_text is None or period is None:
            raise SourceFormatError("SNB RSS EUR item without value or period")
        try:
            value = Decimal(value_text.strip().replace(",", "."))
            multiplier = Decimal(mult_text.strip())
            day = date.fromisoformat(period.strip())
        except (InvalidOperation, ValueError) as err:
            raise SourceFormatError(f"Invalid SNB RSS item {period}") from err
        value = value / multiplier
        if not Decimal("0.3") < value < Decimal(3):
            raise SourceFormatError(f"Implausible EUR/CHF rate {value}")
        rates[day] = FxRate(day, value, SOURCE_SNB)
    if not rates:
        raise SourceFormatError("SNB RSS contains no EUR rate")
    return sorted(rates.values(), key=lambda r: r.day)


class SnbRssFxClient:
    """SNB daily rates (11:00) from the RSS feed; covers ~7 working days."""

    name = SOURCE_SNB

    def __init__(self, session: aiohttp.ClientSession, url: str = SNB_RSS_URL) -> None:
        """Initialise with a shared aiohttp session."""
        self._session = session
        self._url = url

    async def fetch(self, first: date, last: date) -> list[FxRate]:
        """Return the EUR rates of the feed within ``[first, last]``."""
        try:
            async with self._session.get(self._url, timeout=TIMEOUT) as resp:
                if resp.status != 200:
                    raise SourceUnavailableError(f"SNB RSS HTTP {resp.status}")
                text = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SourceUnavailableError(f"SNB RSS request failed: {err}") from err
        return [r for r in parse_snb_rss(text) if first <= r.day <= last]


class FallbackFxSource:
    """Combine sources: earlier sources win per day, later ones fill gaps."""

    def __init__(self, sources: Sequence[FxSource]) -> None:
        """Initialise with sources in priority order."""
        if not sources:
            raise ValueError("At least one source is required")
        self._sources = list(sources)
        self.name = "+".join(s.name for s in self._sources)
        self.last_errors: dict[str, str] = {}

    async def fetch(self, first: date, last: date) -> list[FxRate]:
        """Return merged rates; raise only if every source failed."""
        self.last_errors = {}
        merged: dict[date, FxRate] = {}
        for source in self._sources:
            try:
                rates = await source.fetch(first, last)
            except (SourceUnavailableError, SourceFormatError) as err:
                self.last_errors[source.name] = str(err)
                continue
            for rate in rates:
                merged.setdefault(rate.day, rate)
        if len(self.last_errors) == len(self._sources):
            raise SourceUnavailableError("; ".join(self.last_errors.values()))
        return sorted(merged.values(), key=lambda r: r.day)


class FxTable:
    """Lookup of the rate applicable to a delivery day."""

    def __init__(self, rates: Iterable[FxRate]) -> None:
        """Build the index; an SNB rate wins over another source for a day."""
        by_day: dict[date, FxRate] = {}
        for rate in rates:
            current = by_day.get(rate.day)
            if (
                current is None
                or rate.source == SOURCE_SNB
                or (current.source != SOURCE_SNB)
            ):
                by_day[rate.day] = rate
        self._days = sorted(by_day)
        self._rates = [by_day[d] for d in self._days]

    def __len__(self) -> int:
        """Return the number of publication days."""
        return len(self._days)

    @property
    def last_day(self) -> date | None:
        """Return the most recent publication day."""
        return self._days[-1] if self._days else None

    def rate_for(self, day: date) -> FxRate | None:
        """Return the rate of ``day`` or of the last publication day before it.

        Returns ``None`` if no rate within :data:`MAX_LOOKBACK_DAYS` exists.
        """
        index = bisect_right(self._days, day) - 1
        if index < 0:
            return None
        rate = self._rates[index]
        if day - rate.day > timedelta(days=MAX_LOOKBACK_DAYS):
            return None
        return rate

    def is_final_for(self, day: date) -> bool:
        """Return whether a rate published on or after ``day`` exists.

        If not, the rate returned by :meth:`rate_for` is provisional (the
        delivery day's own rate may still be published).
        """
        return self.last_day is not None and self.last_day >= day
