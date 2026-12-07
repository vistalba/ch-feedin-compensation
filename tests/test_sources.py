from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import aiohttp
import pytest

from ch_feedin_compensation import (
    NoDataError,
    Quarter,
    SourceAuthenticationError,
    SourceFormatError,
    SourceUnavailableError,
    SpotPrice,
    Technology,
)
from ch_feedin_compensation.const import (
    BFE_QUARTERLY_CSV_URL,
    CKAN_PACKAGE_URL,
    SNB_RSS_URL,
)
from ch_feedin_compensation.models import FxRate
from ch_feedin_compensation.sources import (
    BfeReferencePriceClient,
    EcbFxClient,
    EnergyChartsClient,
    EntsoeClient,
    FallbackFxSource,
    FallbackSpotSource,
    FxTable,
    SnbRssFxClient,
    parse_ecb_csv,
    parse_energy_charts,
    parse_entsoe_document,
    parse_quarterly_csv,
    parse_snb_rss,
)

from .conftest import load_fixture
from .fake_http import FakeResponse, FakeSession

ENTSOE_RE = r"web-api\.tp\.entsoe\.eu"
EC_RE = r"api\.energy-charts\.info"
ECB_RE = r"data-api\.ecb\.europa\.eu"
BFE_RE = re.escape(BFE_QUARTERLY_CSV_URL)
CKAN_RE = re.escape(CKAN_PACKAGE_URL)
SNB_RE = re.escape(SNB_RSS_URL)

ENTSOE_XML = """<?xml version="1.0" encoding="utf-8"?>
<Publication_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3">
  <TimeSeries>
    <classificationSequence_AttributeInstanceComponent.position>1</classificationSequence_AttributeInstanceComponent.position>
    <Period>
      <timeInterval><start>2027-01-04T23:00Z</start><end>2027-01-05T00:00Z</end></timeInterval>
      <resolution>PT15M</resolution>
      <Point><position>1</position><price.amount>100.00</price.amount></Point>
      <Point><position>2</position><price.amount>-20.50</price.amount></Point>
      <Point><position>4</position><price.amount>80</price.amount></Point>
    </Period>
  </TimeSeries>
  <TimeSeries>
    <classificationSequence_AttributeInstanceComponent.position>2</classificationSequence_AttributeInstanceComponent.position>
    <Period>
      <timeInterval><start>2027-01-04T23:00Z</start><end>2027-01-05T00:00Z</end></timeInterval>
      <resolution>PT60M</resolution>
      <Point><position>1</position><price.amount>999</price.amount></Point>
    </Period>
  </TimeSeries>
</Publication_MarketDocument>
"""

ENTSOE_ACK = """<?xml version="1.0" encoding="utf-8"?>
<Acknowledgement_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-1:acknowledgementdocument:7:0">
  <Reason><code>999</code><text>No matching data found</text></Reason>
</Acknowledgement_MarketDocument>
"""


# -- RMP ------------------------------------------------------------------


def test_parse_rmp_csv(rmp_csv: str) -> None:
    table = parse_quarterly_csv(rmp_csv)
    q2 = table[(Quarter(2026, 2), Technology.PHOTOVOLTAIC)]
    assert q2.chf_per_mwh == Decimal("38.96")
    assert q2.chf_per_kwh == Decimal("0.03896")
    assert q2.volume_mwh == Decimal(2054782)
    assert table[(Quarter(2026, 3), Technology.PHOTOVOLTAIC)].chf_per_kwh == Decimal(
        "0.0854"
    )
    assert table[(Quarter(2026, 3), Technology.HYDRO)].chf_per_mwh == Decimal("132.69")
    assert (Quarter(2026, 4), Technology.PHOTOVOLTAIC) not in table


@pytest.mark.parametrize(
    "text",
    [
        "foo,bar\n1,2\n",
        "Year,Period,Days,Price_pv_CHF_MWh\n2026,Q5,90,10\n",
        "Year,Period,Days,Price_pv_CHF_MWh\n2026,Q1,90,abc\n",
        "Year,Period,Days,Price_pv_CHF_MWh\n2026,Q1,90,5000\n",
        "Year,Period,Days,Price_pv_CHF_MWh\n",
    ],
)
def test_parse_rmp_csv_errors(text: str) -> None:
    with pytest.raises(SourceFormatError):
        parse_quarterly_csv(text)


def test_parse_rmp_csv_skips_empty() -> None:
    text = "﻿Year,Period,Days,Price_pv_CHF_MWh,Price_wasserkraft_CHF_MWh\n"
    text += "2026,Q1,90,100.5,\n,,,,\n"
    table = parse_quarterly_csv(text)
    assert list(table) == [(Quarter(2026, 1), Technology.PHOTOVOLTAIC)]


async def test_rmp_fetch_conditional(rmp_csv: str) -> None:
    fake = FakeSession()
    fake.add(
        BFE_RE,
        FakeResponse(
            200, rmp_csv, {"ETag": '"abc"', "Last-Modified": "Tue, 13 Oct 2026"}
        ),
    )
    fake.add(BFE_RE, FakeResponse(304))
    fake.add(BFE_RE, FakeResponse(500))
    fake.add(BFE_RE, FakeResponse(exception=aiohttp.ClientError("boom")))
    client = BfeReferencePriceClient(fake.as_session())
    result = await client.fetch()
    assert not result.not_modified
    assert result.etag == '"abc"'
    assert result.prices is not None
    result = await client.fetch(etag='"abc"', last_modified="x")
    assert result.not_modified
    assert fake.calls[1].headers == {"If-None-Match": '"abc"', "If-Modified-Since": "x"}
    with pytest.raises(SourceUnavailableError):
        await client.fetch()
    with pytest.raises(SourceUnavailableError):
        await client.fetch()


async def test_rmp_fetch_latin1() -> None:
    fake = FakeSession()
    body = "Year,Period,Days,Price_pv_CHF_MWh,Note\n2026,Q1,90,1,\xe4\n"
    fake.add(BFE_RE, FakeResponse(200, body.encode("latin-1")))
    result = await BfeReferencePriceClient(fake.as_session()).fetch()
    assert result.prices is not None


async def test_rmp_resolve_url() -> None:
    payload = {
        "result": {
            "resources": [
                {"identifier": "BFE-B-0072", "download_url": "https://x/monthly.csv"},
                {"identifier": "BFE-B-0071", "download_url": "https://x/q.csv"},
            ]
        }
    }
    fake = FakeSession()
    fake.add(CKAN_RE, FakeResponse(403))
    fake.add(CKAN_RE, FakeResponse(200, json.dumps({"x": 1})))
    fake.add(CKAN_RE, FakeResponse(exception=aiohttp.ClientError()))
    fake.add(CKAN_RE, FakeResponse(200, json.dumps(payload)))
    client = BfeReferencePriceClient(fake.as_session())
    assert await client.resolve_url() == BFE_QUARTERLY_CSV_URL
    assert await client.resolve_url() == BFE_QUARTERLY_CSV_URL
    assert await client.resolve_url() == BFE_QUARTERLY_CSV_URL
    assert await client.resolve_url() == "https://x/q.csv"


# -- Spot -----------------------------------------------------------------


def test_parse_entsoe_curve_a03() -> None:
    prices = parse_entsoe_document(ENTSOE_XML)
    assert [p.eur_per_mwh for p in prices] == [
        Decimal(100),
        Decimal("-20.50"),
        Decimal("-20.50"),  # omitted position 3 repeats previous
        Decimal(80),
    ]
    assert all(p.minutes == 15 for p in prices)
    assert prices[0].start == datetime(2027, 1, 4, 23, tzinfo=UTC)
    assert prices[0].end == datetime(2027, 1, 4, 23, 15, tzinfo=UTC)


def test_parse_entsoe_errors() -> None:
    with pytest.raises(NoDataError, match="No matching"):
        parse_entsoe_document(ENTSOE_ACK)
    with pytest.raises(SourceFormatError):
        parse_entsoe_document("<not xml")
    with pytest.raises(SourceFormatError):
        parse_entsoe_document("<Other/>")
    with pytest.raises(SourceFormatError):
        parse_entsoe_document(ENTSOE_XML.replace("PT15M", "P1D"))


async def test_entsoe_client() -> None:
    fake = FakeSession()
    fake.add(ENTSOE_RE, FakeResponse(200, ENTSOE_XML))
    fake.add(ENTSOE_RE, FakeResponse(401, "Unauthorized"))
    fake.add(ENTSOE_RE, FakeResponse(400, ENTSOE_ACK))
    fake.add(ENTSOE_RE, FakeResponse(503, ""))
    fake.add(ENTSOE_RE, FakeResponse(exception=TimeoutError()))
    client = EntsoeClient(fake.as_session(), "token")
    start = datetime(2027, 1, 4, 23, tzinfo=UTC)
    end = start + timedelta(hours=1)
    assert len(await client.fetch(start, end)) == 4
    assert fake.calls[0].params is not None
    assert fake.calls[0].params["in_Domain"] == "10YCH-SWISSGRIDZ"
    with pytest.raises(SourceAuthenticationError):
        await client.fetch(start, end)
    assert await client.fetch(start, end) == []
    with pytest.raises(SourceUnavailableError):
        await client.fetch(start, end)
    with pytest.raises(SourceUnavailableError):
        await client.fetch(start, end)


async def test_entsoe_client_chunks() -> None:
    fake = FakeSession()
    fake.add(ENTSOE_RE, FakeResponse(200, ENTSOE_ACK))
    client = EntsoeClient(fake.as_session(), "token")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    assert await client.fetch(start, start + timedelta(days=200)) == []
    assert len(fake.calls) == 3


def test_parse_energy_charts_fixture() -> None:
    payload = json.loads(load_fixture("energycharts_ch.json"))
    prices = parse_energy_charts(payload)
    assert prices[0].minutes == 60
    assert prices[0].eur_per_mwh == Decimal("231.0")
    assert prices[0].start == datetime(2026, 10, 24, 22, tzinfo=UTC)


def test_parse_energy_charts_variants() -> None:
    quarter = {
        "unix_seconds": [0, 900, 1800],
        "price": [1.0, None, 3.0],
        "unit": "EUR / MWh",
    }
    prices = parse_energy_charts(quarter)
    assert [p.minutes for p in prices] == [15, 15]
    assert parse_energy_charts({"unix_seconds": [], "price": []}) == []
    assert parse_energy_charts({"unix_seconds": [0], "price": [1]})[0].minutes == 60
    for bad in (
        {},
        {"unix_seconds": [0], "price": []},
        {"unix_seconds": [0, 60], "price": [1, 2]},
        {"unix_seconds": [0], "price": [1], "unit": "EUR / kWh"},
    ):
        with pytest.raises(SourceFormatError):
            parse_energy_charts(bad)


async def test_energy_charts_client() -> None:
    fake = FakeSession()
    fake.add(EC_RE, FakeResponse(200, load_fixture("energycharts_ch.json")))
    fake.add(EC_RE, FakeResponse(404))
    fake.add(EC_RE, FakeResponse(500))
    client = EnergyChartsClient(fake.as_session())
    start = datetime(2026, 10, 24, 22, tzinfo=UTC)
    end = start + timedelta(hours=3)
    assert len(await client.fetch(start, end)) == 3
    assert fake.calls[0].params == {
        "bzn": "CH",
        "start": "2026-10-25",
        "end": "2026-10-25",
    }
    assert await client.fetch(start, end) == []
    with pytest.raises(SourceUnavailableError):
        await client.fetch(start, end)


class _Source:
    def __init__(self, name: str, result: list[SpotPrice] | Exception) -> None:
        self.name = name
        self._result = result

    async def fetch(self, start: datetime, end: datetime) -> list[SpotPrice]:
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


async def test_fallback_spot_source() -> None:
    price = SpotPrice(datetime(2027, 1, 1, tzinfo=UTC), 60, Decimal(1))
    start = datetime(2027, 1, 1, tzinfo=UTC)
    end = start + timedelta(hours=1)
    source = FallbackSpotSource(
        [_Source("A", SourceAuthenticationError("bad")), _Source("B", [price])]
    )
    assert await source.fetch(start, end) == [price]
    assert source.last_used == "B"
    assert "A" in source.last_errors

    only_auth = FallbackSpotSource([_Source("A", SourceAuthenticationError("bad"))])
    with pytest.raises(SourceAuthenticationError):
        await only_auth.fetch(start, end)

    broken = FallbackSpotSource(
        [
            _Source("A", SourceUnavailableError("x")),
            _Source("B", SourceFormatError("y")),
        ]
    )
    with pytest.raises(SourceUnavailableError):
        await broken.fetch(start, end)

    empty = FallbackSpotSource([_Source("A", [])])
    assert await empty.fetch(start, end) == []
    assert empty.last_used is None
    with pytest.raises(ValueError, match="At least one"):
        FallbackSpotSource([])


def test_spot_price_validation() -> None:
    with pytest.raises(ValueError, match="resolution"):
        SpotPrice(datetime(2027, 1, 1, tzinfo=UTC), 5, Decimal(1))


# -- FX -------------------------------------------------------------------


def test_parse_snb_rss_fixture() -> None:
    rates = parse_snb_rss(load_fixture("snb_rss_de.xml"))
    assert len(rates) == 7
    assert rates[-1] == FxRate(date(2026, 12, 4), Decimal("0.9227"), "SNB")
    assert rates[0].day == date(2026, 11, 26)


def test_parse_snb_rss_errors() -> None:
    with pytest.raises(SourceFormatError):
        parse_snb_rss("<rss")
    with pytest.raises(SourceFormatError, match="no EUR"):
        parse_snb_rss("<rss><channel/></rss>")


def test_parse_ecb_fixture() -> None:
    rates = parse_ecb_csv(load_fixture("ecb_chf.csv"))
    assert rates[0] == FxRate(date(2026, 11, 26), Decimal("0.9153"), "ECB")
    with pytest.raises(SourceFormatError):
        parse_ecb_csv("a,b\n1,2\n")
    with pytest.raises(SourceFormatError):
        parse_ecb_csv("TIME_PERIOD,OBS_VALUE\n2026-01-01,9.5\n")


async def test_fx_clients() -> None:
    fake = FakeSession()
    fake.add(SNB_RE, FakeResponse(200, load_fixture("snb_rss_de.xml")))
    fake.add(SNB_RE, FakeResponse(500))
    fake.add(SNB_RE, FakeResponse(exception=aiohttp.ClientError()))
    fake.add(ECB_RE, FakeResponse(200, load_fixture("ecb_chf.csv")))
    fake.add(ECB_RE, FakeResponse(404))
    fake.add(ECB_RE, FakeResponse(200, ""))
    fake.add(ECB_RE, FakeResponse(502))
    fake.add(ECB_RE, FakeResponse(exception=aiohttp.ClientError()))
    snb = SnbRssFxClient(fake.as_session())
    ecb = EcbFxClient(fake.as_session())
    first, last = date(2026, 12, 1), date(2026, 12, 31)
    assert [r.day.day for r in await snb.fetch(first, last)] == [1, 2, 3, 4]
    for _ in range(2):
        with pytest.raises(SourceUnavailableError):
            await snb.fetch(first, last)
    first, last = date(2026, 11, 26), date(2026, 12, 4)
    assert len(await ecb.fetch(first, last)) == 7
    assert await ecb.fetch(first, last) == []
    assert await ecb.fetch(first, last) == []
    for _ in range(2):
        with pytest.raises(SourceUnavailableError):
            await ecb.fetch(first, last)


async def test_fallback_fx_prefers_first_source() -> None:
    fake = FakeSession()
    fake.add(SNB_RE, FakeResponse(200, load_fixture("snb_rss_de.xml")))
    fake.add(SNB_RE, FakeResponse(500))
    fake.add(ECB_RE, FakeResponse(200, load_fixture("ecb_chf.csv")))
    fake.add(ECB_RE, FakeResponse(500))
    combined = FallbackFxSource(
        [SnbRssFxClient(fake.as_session()), EcbFxClient(fake.as_session())]
    )
    rates = await combined.fetch(date(2026, 11, 1), date(2026, 12, 4))
    by_day = {r.day: r for r in rates}
    assert by_day[date(2026, 12, 4)].source == "SNB"
    assert by_day[date(2026, 12, 4)].chf_per_eur == Decimal("0.9227")
    with pytest.raises(SourceUnavailableError):
        await combined.fetch(date(2026, 11, 1), date(2026, 12, 4))
    with pytest.raises(ValueError, match="At least one"):
        FallbackFxSource([])


def test_fx_table_lookup() -> None:
    table = FxTable(
        [
            FxRate(date(2026, 12, 4), Decimal("0.9223"), "ECB"),
            FxRate(date(2026, 12, 4), Decimal("0.9227"), "SNB"),
            FxRate(date(2026, 12, 4), Decimal("0.9000"), "ECB"),
            FxRate(date(2026, 12, 3), Decimal("0.9187"), "ECB"),
        ]
    )
    assert len(table) == 2
    saturday = date(2026, 12, 5)
    assert table.rate_for(saturday) == FxRate(
        date(2026, 12, 4), Decimal("0.9227"), "SNB"
    )
    assert table.rate_for(date(2026, 12, 1)) is None
    assert table.rate_for(date(2027, 1, 30)) is None
    assert table.is_final_for(date(2026, 12, 4))
    assert not table.is_final_for(saturday)
    assert FxTable([]).last_day is None
