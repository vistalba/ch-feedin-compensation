# ch-feedin-compensation

> **Work in Progress** – API may change until 1.0.

Python client library for the Swiss feed-in compensation (Einspeisevergütung).
It powers the Home Assistant integration
[homeassistant-ch-feedin-compensation](https://github.com/vistalba/homeassistant-ch-feedin-compensation)
but has no Home Assistant dependency.

## Features

- **Reference market prices (RMP)** per quarter and technology from the Swiss
  Federal Office of Energy (BFE, dataset BFE-DS-0020), with ETag/Last-Modified
  conditional downloads.
- **Day-ahead spot prices CH** from ENTSO-E (token) with Energy-Charts as
  fallback (no token, CC BY 4.0). 15 and 60 minute resolutions.
- **EUR/CHF daily rates** from the SNB RSS feed (11:00 rates), ECB reference
  rate as labelled fallback for days without a stored SNB rate.
- **Time-versioned legal rules**:
  | Rule | Period | Compensation per kWh |
  |---|---|---|
  | `r2026` | 2026 | max(RMP_Q, minimum) |
  | `r2027_trans` | 2027, existing plants without smart meter (Art. 80c EnV) | max(RMP_Q, minimum) |
  | `r2027_spot` | from 2027 | spot × SNB rate + max(0, minimum − RMP_Q) |
  | `custom_fixed` / `custom_entity` | any | agreed price |
- **Statutory minimum** (Art. 12 Abs. 1bis EnV 2026 / Art. 12a EnV 2027): PV < 30 kW
  6 Rp., PV ≥ 30 kW with self-consumption 180/P Rp., without 6.2 Rp., hydro < 150 kW
  12 Rp., none from 150 kW.
- **Calculator** with `Decimal` arithmetic: hourly compensation, provisional and
  estimated prices, quarter-hour weighting, negative price handling, surcharge,
  VAT.
- **Back-fill planning** for cumulative statistics (rewrite from a start hour,
  invariant check).

## Example

```python
from datetime import date
from decimal import Decimal

import aiohttp

from ch_feedin_compensation import (
    CompensationCalculator, ConfigHistory, ConfigSnapshot, HourEnergy, PriceData,
)
from ch_feedin_compensation.sources import BfeReferencePriceClient

async def main(hours: list[HourEnergy]) -> None:
    async with aiohttp.ClientSession() as session:
        rmp = (await BfeReferencePriceClient(session).fetch()).prices or {}
    history = ConfigHistory.of(
        [ConfigSnapshot(date(2020, 1, 1), capacity_kwp=Decimal("9.8"))]
    )
    results = CompensationCalculator(history, PriceData(rmp=rmp)).calculate(hours)
    print(sum(r.compensation_chf for r in results))
```

## Disclaimer

Estimates for visualisation only, not a binding statement. Your grid operator's
invoice prevails.

## License

MIT
