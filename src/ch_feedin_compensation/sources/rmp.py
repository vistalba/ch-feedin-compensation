"""Quarterly reference market prices (RMP) published by the BFE.

Dataset BFE-DS-0020 on opendata.swiss, resource BFE-B-0071 (CSV). Columns:
``Year, Period, Days`` and per technology ``Volume_<tech>_MWh`` and
``Price_<tech>_CHF_MWh``. Prices exclude VAT. Publication by the 10th working
day after the end of the quarter, 12:00.
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import aiohttp

from ..const import (
    BFE_CSV_TECHNOLOGY,
    BFE_QUARTERLY_CSV_URL,
    CKAN_PACKAGE_URL,
    CKAN_QUARTERLY_RESOURCE_IDENTIFIER,
    Technology,
)
from ..exceptions import SourceFormatError, SourceUnavailableError
from ..models import ReferencePrice
from ..timeutil import Quarter

_LOGGER = logging.getLogger(__name__)

REQUIRED_COLUMNS = ("Year", "Period")
PLAUSIBLE_RANGE_CHF_MWH = (Decimal(-500), Decimal(1000))
TIMEOUT = aiohttp.ClientTimeout(total=30)

RmpTable = dict[tuple[Quarter, Technology], ReferencePrice]


@dataclass(frozen=True, slots=True)
class RmpFetchResult:
    """Result of a (conditional) download."""

    prices: RmpTable | None
    """Parsed prices, ``None`` if the server answered 304 Not Modified."""
    etag: str | None
    last_modified: str | None
    url: str

    @property
    def not_modified(self) -> bool:
        """Return whether the server reported no change."""
        return self.prices is None


def parse_quarterly_csv(text: str) -> RmpTable:
    """Parse the BFE quarterly CSV.

    Rows with an empty price for a technology are skipped for that technology.
    Raises :class:`SourceFormatError` if the structure is not recognised or a
    value is implausible.
    """
    text = text.lstrip("﻿")
    reader = csv.DictReader(io.StringIO(text))
    header = reader.fieldnames or []
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    price_columns = {
        tech: f"Price_{prefix}_CHF_MWh" for tech, prefix in BFE_CSV_TECHNOLOGY.items()
    }
    if missing or price_columns[Technology.PHOTOVOLTAIC] not in header:
        raise SourceFormatError(f"Unexpected RMP CSV header: {header}")

    table: RmpTable = {}
    for line_no, row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in row.values()):
            continue
        try:
            quarter = Quarter(int(row["Year"]), _parse_period(row["Period"]))
        except (TypeError, ValueError) as err:
            raise SourceFormatError(f"Invalid period in line {line_no}") from err
        for tech, column in price_columns.items():
            raw = (row.get(column) or "").strip()
            if not raw:
                continue
            price = _decimal(raw, line_no, column)
            low, high = PLAUSIBLE_RANGE_CHF_MWH
            if not low <= price <= high:
                raise SourceFormatError(
                    f"Implausible RMP {price} CHF/MWh in line {line_no} ({column})"
                )
            volume_raw = (
                row.get(f"Volume_{BFE_CSV_TECHNOLOGY[tech]}_MWh") or ""
            ).strip()
            volume = _decimal(volume_raw, line_no, "volume") if volume_raw else None
            table[(quarter, tech)] = ReferencePrice(quarter, tech, price, volume)
    if not table:
        raise SourceFormatError("RMP CSV contains no prices")
    return table


def _parse_period(value: str) -> int:
    value = value.strip().upper()
    if len(value) == 2 and value[0] == "Q" and value[1] in "1234":
        return int(value[1])
    raise ValueError(value)


def _decimal(raw: str, line_no: int, column: str) -> Decimal:
    try:
        return Decimal(raw.replace("'", ""))
    except InvalidOperation as err:
        raise SourceFormatError(
            f"Invalid number {raw!r} in line {line_no} ({column})"
        ) from err


class BfeReferencePriceClient:
    """Download the BFE quarterly RMP CSV with conditional requests."""

    def __init__(
        self, session: aiohttp.ClientSession, url: str = BFE_QUARTERLY_CSV_URL
    ) -> None:
        """Initialise with a shared aiohttp session."""
        self._session = session
        self.url = url

    async def resolve_url(self) -> str:
        """Look up the current CSV URL in the opendata.swiss CKAN metadata.

        Falls back to the configured URL if CKAN is unreachable or the resource
        is not found. The CKAN API is optional: it only protects against a
        changed download URL.
        """
        try:
            async with self._session.get(CKAN_PACKAGE_URL, timeout=TIMEOUT) as resp:
                if resp.status != 200:
                    return self.url
                payload: Any = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return self.url
        try:
            for resource in payload["result"]["resources"]:
                if resource.get("identifier") == CKAN_QUARTERLY_RESOURCE_IDENTIFIER:
                    url = resource.get("download_url") or resource.get("url")
                    if isinstance(url, str) and url.startswith("https://"):
                        self.url = url
                        break
        except (KeyError, TypeError):
            _LOGGER.debug("Unexpected CKAN payload, keeping %s", self.url)
        return self.url

    async def fetch(
        self, etag: str | None = None, last_modified: str | None = None
    ) -> RmpFetchResult:
        """Download and parse the CSV; honour ETag / Last-Modified."""
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        try:
            async with self._session.get(
                self.url, headers=headers, timeout=TIMEOUT
            ) as resp:
                if resp.status == 304:
                    return RmpFetchResult(None, etag, last_modified, self.url)
                if resp.status != 200:
                    raise SourceUnavailableError(
                        f"BFE RMP download failed with HTTP {resp.status}"
                    )
                raw = await resp.read()
                new_etag = resp.headers.get("ETag")
                new_last_modified = resp.headers.get("Last-Modified")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SourceUnavailableError(f"BFE RMP download failed: {err}") from err
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        return RmpFetchResult(
            parse_quarterly_csv(text), new_etag, new_last_modified, self.url
        )
