# DH-905 on Dhan's expired options API

`POST /v2/charts/rollingoption` answers

```json
{"errorType": "Input_Exception", "errorCode": "DH-905", "errorMessage": "Missing required fields, bad values for parameters etc."}
```

although every field is right and your Data API plan is active? **Your date range is probably too long.** Ask for one day at a time, with the same date in `fromDate` and `toDate`. You don't need dhan-gateway for this.

Many examples still ask for a whole month. Dhan's [documentation](https://docs.dhanhq.co/api/v2/expired-options-data/get-expired-options-data) now says "up to one day", and its team [announced the same on the forum](https://madefortrade.in/t/95361) in October 2026.

## What Dhan accepts

Tested on 28 December 2026 with NIFTY, on one account with an active Data API plan:

| `fromDate` to `toDate` | Answer |
| --- | --- |
| 22 to 22 December | 390 one-minute candles |
| 22 to 23 December | 780 candles, both days |
| 21 to 23 December | DH-905 |
| Friday 18 to Monday 21 December | DH-905: weekends count |
| 1 to 31 January 2023 | DH-905 |

Two days in a row worked in this test, but only one is documented. Numbers or strings (`13` or `"13"`) made no difference.

If a single trading day fails for you too, the cause is something else: ask Dhan, and include the exact request.

## A request that works

```bash
curl https://api.dhan.co/v2/charts/rollingoption \
  -H "Content-Type: application/json" -H "access-token: $DHAN_ACCESS_TOKEN" \
  -d '{"exchangeSegment": "NSE_FNO", "securityId": "13", "instrument": "OPTIDX",
       "expiryFlag": "WEEK", "expiryCode": "1", "strike": "ATM", "drvOptionType": "CALL", "interval": "1",
       "requiredData": ["open", "high", "low", "close", "volume", "oi", "iv", "strike", "spot"],
       "fromDate": "2026-12-22", "toDate": "2026-12-22"}'
```

With the official `dhanhq` package (2.3.0), use the same dates and `instrument_type="OPTIDX"` in `expired_options_data(...)`.

## Several days in Python

This asks for one day at a time and writes a CSV file. It needs Python 3.10 or newer, `pip install requests` and your access token in `DHAN_ACCESS_TOKEN`.

```python
import csv
import os
import time
from datetime import date, datetime, timedelta, timezone

import requests

FIRST, LAST = date(2026, 12, 18), date(2026, 12, 22)
OPTION_TYPE = "CALL"  # or "PUT"
FIELDS = ["open", "high", "low", "close", "volume", "oi", "iv", "strike", "spot"]
IST = timezone(timedelta(hours=5, minutes=30))

with open(f"nifty-atm-{OPTION_TYPE}-{FIRST}-{LAST}.csv", "w", newline="") as file:
    writer = csv.writer(file)
    writer.writerow(["time", *FIELDS])
    day = FIRST
    while day <= LAST:
        response = requests.post(
            "https://api.dhan.co/v2/charts/rollingoption",
            headers={"access-token": os.environ["DHAN_ACCESS_TOKEN"]},
            json={
                "exchangeSegment": "NSE_FNO", "securityId": "13", "instrument": "OPTIDX",
                "expiryFlag": "WEEK", "expiryCode": "1", "strike": "ATM", "drvOptionType": OPTION_TYPE,
                "interval": "1", "requiredData": FIELDS, "fromDate": str(day), "toDate": str(day),
            },
            timeout=30,
        )
        if not response.ok:
            raise SystemExit(f"{day}: HTTP {response.status_code} {response.text}")
        candles = response.json()["data"]["ce" if OPTION_TYPE == "CALL" else "pe"]
        for timestamp, *values in zip(candles["timestamp"], *(candles[name] for name in FIELDS), strict=True):
            writer.writerow([datetime.fromtimestamp(timestamp, IST).isoformat(), *values])
        print(day, len(candles["timestamp"]), "candles")  # 0 on weekends and holidays
        day += timedelta(days=1)
        time.sleep(0.25)  # Dhan allows 5 requests a second
```

## No error, but no candles either

These return HTTP 200 with empty lists:

- `"instrument": "INDEX"`. For index options it must be `OPTIDX`.
- SENSEX (`51`) with `NSE_FNO`. It needs `BSE_FNO`.
- A strike beyond the range Dhan stores, such as `ATM+11`.
- A weekend or holiday.

`"expiryCode": "0"` gives DH-905 with a clearer message, "expiryCode is required". Use 1 for the nearest expiry.

## The strike changes from row to row

The answer follows the market, not one contract. `ATM` is whichever strike is nearest to the index in that minute, so the `strike` column changes during the day. Don't read the `close` column as the price of an option you bought: that is a different contract every time the strike changes.

Picking the rows with your strike is not enough either: the data doesn't say which expiry it belongs to, and that changes too. dhan-gateway works out both for NIFTY, BANKNIFTY, FINNIFTY and SENSEX, and lists the periods where it can't: [past option candles](past-options.md).
