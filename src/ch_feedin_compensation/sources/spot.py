"""Day-ahead spot prices for the Swiss market area.

Two sources: ENTSO-E Transparency (token required) and Energy-Charts
(no token, CC BY 4.0). Both return prices in EUR/MWh.
"""

from __future__ import annotations

import itertools
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import aiohttp

from ..const import ENERGY_CHARTS_URL, ENTSOE_DOMAIN_CH, ENTSOE_URL
from ..exceptions import (
    NoDataError,
    SourceAuthenticationError,
    SourceFormatError,
    SourceUnavailableError,
)
from ..models import SpotPrice
from ..timeutil import ensure_aware, local_date

_LOGGER = logging.getLogger(__name__)
TIMEOUT = aiohttp.ClientTimeout(total=60)
_RESOLUTION_RE = re.compile(r"^PT(\d+)M$")


class SpotPriceSource(Protocol):
    """Interface of a spot price source."""

    name: str

    async def fetch(self, start: datetime, end: datetime) -> list[SpotPrice]:
        """Return prices whose market time unit starts in ``[start, end)``."""


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(element: ET.Element, name: str) -> ET.Element | None:
    for child in element:
        if _strip_ns(child.tag) == name:
            return child
    return None


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _strip_ns(child.tag) == name]


def _text(element: ET.Element | None) -> str:
    if element is None or element.text is None:
        raise SourceFormatError("Missing element in ENTSO-E document")
    return element.text.strip()


def parse_entsoe_document(xml_text: str) -> list[SpotPrice]:
    """Parse an ENTSO-E A44 publication document.

    Handles 15 and 60 minute resolutions and curve type A03 (omitted positions
    repeat the previous value). When several classification sequences are
    present, only the first (position 1) is used.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise SourceFormatError("ENTSO-E answer is not valid XML") from err
    if _strip_ns(root.tag) == "Acknowledgement_MarketDocument":
        reason = root.find(".//{*}Reason/{*}text")
        message = reason.text if reason is not None and reason.text else "no data"
        raise NoDataError(f"ENTSO-E: {message}")
    if _strip_ns(root.tag) != "Publication_MarketDocument":
        raise SourceFormatError(f"Unexpected ENTSO-E document {root.tag}")

    series = _children(root, "TimeSeries")
    sequenced = [
        ts
        for ts in series
        if (
            seq := _child(
                ts, "classificationSequence_AttributeInstanceComponent.position"
            )
        )
        is not None
        and (seq.text or "").strip() == "1"
    ]
    if sequenced:
        series = sequenced

    prices: dict[datetime, SpotPrice] = {}
    for ts in series:
        for period in _children(ts, "Period"):
            interval = _child(period, "timeInterval")
            if interval is None:
                raise SourceFormatError("ENTSO-E period without timeInterval")
            start = _parse_entsoe_time(_text(_child(interval, "start")))
            end = _parse_entsoe_time(_text(_child(interval, "end")))
            match = _RESOLUTION_RE.match(_text(_child(period, "resolution")))
            if match is None:
                raise SourceFormatError("Unsupported ENTSO-E resolution")
            minutes = int(match.group(1))
            step = timedelta(minutes=minutes)
            points: dict[int, Decimal] = {}
            for point in _children(period, "Point"):
                position = int(_text(_child(point, "position")))
                points[position] = _to_decimal(_text(_child(point, "price.amount")))
            count = int((end - start) / step)
            last: Decimal | None = None
            for position in range(1, count + 1):
                value = points.get(position, last)
                if value is None:
                    continue
                last = value
                moment = start + (position - 1) * step
                prices[moment] = SpotPrice(moment, minutes, value)
    return sorted(prices.values(), key=lambda p: p.start)


def _parse_entsoe_time(value: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
    except ValueError as err:
        raise SourceFormatError(f"Invalid ENTSO-E time {value!r}") from err


def _to_decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except InvalidOperation as err:
        raise SourceFormatError(f"Invalid price {value!r}") from err


class EntsoeClient:
    """ENTSO-E Transparency Platform day-ahead prices (document type A44)."""

    name = "ENTSO-E Transparency Platform"

    def __init__(self, session: aiohttp.ClientSession, token: str) -> None:
        """Initialise with session and security token."""
        self._session = session
        self._token = token

    async def fetch(self, start: datetime, end: datetime) -> list[SpotPrice]:
        """Fetch prices for ``[start, end)``; requests are split per 90 days."""
        ensure_aware(start)
        ensure_aware(end)
        result: list[SpotPrice] = []
        chunk_start = start.astimezone(UTC)
        end_utc = end.astimezone(UTC)
        while chunk_start < end_utc:
            chunk_end = min(chunk_start + timedelta(days=90), end_utc)
            try:
                result.extend(await self._fetch_chunk(chunk_start, chunk_end))
            except NoDataError:
                _LOGGER.debug("No ENTSO-E data for %s - %s", chunk_start, chunk_end)
            chunk_start = chunk_end
        return [p for p in result if start <= p.start < end]

    async def _fetch_chunk(self, start: datetime, end: datetime) -> list[SpotPrice]:
        params = {
            "securityToken": self._token,
            "documentType": "A44",
            "in_Domain": ENTSOE_DOMAIN_CH,
            "out_Domain": ENTSOE_DOMAIN_CH,
            "periodStart": start.strftime("%Y%m%d%H%M"),
            "periodEnd": end.strftime("%Y%m%d%H%M"),
        }
        try:
            async with self._session.get(
                ENTSOE_URL, params=params, timeout=TIMEOUT
            ) as resp:
                text = await resp.text()
                if resp.status in (401, 403):
                    raise SourceAuthenticationError("ENTSO-E rejected the token")
                if resp.status == 400 and "Acknowledgement" in text:
                    return parse_entsoe_document(text)
                if resp.status != 200:
                    raise SourceUnavailableError(f"ENTSO-E HTTP {resp.status}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SourceUnavailableError(f"ENTSO-E request failed: {err}") from err
        return parse_entsoe_document(text)


def parse_energy_charts(payload: Any) -> list[SpotPrice]:
    """Parse an Energy-Charts ``/price`` answer (EUR/MWh)."""
    try:
        seconds: Sequence[int] = payload["unix_seconds"]
        values: Sequence[float | None] = payload["price"]
        unit: str = payload.get("unit", "EUR / MWh")
    except (KeyError, TypeError) as err:
        raise SourceFormatError("Unexpected Energy-Charts payload") from err
    if unit.replace(" ", "").upper() != "EUR/MWH":
        raise SourceFormatError(f"Unexpected Energy-Charts unit {unit!r}")
    if len(seconds) != len(values):
        raise SourceFormatError("Energy-Charts arrays differ in length")
    if not seconds:
        return []
    minutes = _detect_resolution(seconds)
    prices = []
    for ts, value in zip(seconds, values, strict=True):
        if value is None:
            continue
        start = datetime.fromtimestamp(ts, tz=UTC)
        prices.append(SpotPrice(start, minutes, _to_decimal(value)))
    return prices


def _detect_resolution(seconds: Sequence[int]) -> int:
    if len(seconds) < 2:
        return 60
    deltas = {b - a for a, b in itertools.pairwise(seconds)}
    step = min(deltas)
    if step not in (900, 1800, 3600):
        raise SourceFormatError(f"Unsupported Energy-Charts step {step}s")
    return step // 60


class EnergyChartsClient:
    """Energy-Charts day-ahead prices for bidding zone CH (no token)."""

    name = "Energy-Charts"

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialise with a shared aiohttp session."""
        self._session = session

    async def fetch(self, start: datetime, end: datetime) -> list[SpotPrice]:
        """Fetch prices for ``[start, end)`` (local-day granularity request)."""
        ensure_aware(start)
        ensure_aware(end)
        params = {
            "bzn": "CH",
            "start": local_date(start).isoformat(),
            "end": local_date(end).isoformat(),
        }
        try:
            async with self._session.get(
                ENERGY_CHARTS_URL, params=params, timeout=TIMEOUT
            ) as resp:
                if resp.status == 404:
                    return []
                if resp.status != 200:
                    raise SourceUnavailableError(f"Energy-Charts HTTP {resp.status}")
                payload = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise SourceUnavailableError(f"Energy-Charts failed: {err}") from err
        return [p for p in parse_energy_charts(payload) if start <= p.start < end]


class FallbackSpotSource:
    """Try sources in order; authentication errors of the primary are reported."""

    def __init__(self, sources: Sequence[SpotPriceSource]) -> None:
        """Initialise with sources in priority order."""
        if not sources:
            raise ValueError("At least one source is required")
        self._sources = list(sources)
        self.name = self._sources[0].name
        self.last_used: str | None = None
        self.last_errors: dict[str, str] = {}

    async def fetch(self, start: datetime, end: datetime) -> list[SpotPrice]:
        """Return prices from the first source that delivers data."""
        self.last_errors = {}
        auth_error: SourceAuthenticationError | None = None
        for source in self._sources:
            try:
                prices = await source.fetch(start, end)
            except SourceAuthenticationError as err:
                auth_error = err
                self.last_errors[source.name] = str(err)
                continue
            except (SourceUnavailableError, SourceFormatError) as err:
                self.last_errors[source.name] = str(err)
                continue
            if prices:
                self.last_used = source.name
                return prices
        if auth_error is not None and len(self.last_errors) == len(self._sources):
            raise auth_error
        if len(self.last_errors) == len(self._sources):
            raise SourceUnavailableError("; ".join(self.last_errors.values()))
        self.last_used = None
        return []
