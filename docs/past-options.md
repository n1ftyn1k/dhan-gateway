# Past option candles

Needs dhan-gateway 0.6.0 or newer and Dhan's [Data API plan](https://docs.dhanhq.co/pricing).

What did the NIFTY 25,400 call of 29 December cost on the morning of the 21st? Dhan's past option data cannot be asked that way: it goes by distance from the market ("two strikes above, nearest week"), so the contract behind it changes from minute to minute, and it does not say which expiry it is. The gateway works out where your contract was in every minute, fetches those pieces and joins them:

```bash
curl -H "X-API-Key: $KEY" "http://127.0.0.1:5003/api/v1/past-option/NIFTY/2026-12-29/25400/CE?from_date=2026-12-21&to_date=2026-12-24&interval=15"
```

The answer has `data`, a list of candles with `open`, `high`, `low`, `close`, `volume`, `open_interest`, `spot` (the index), `implied_volatility` and the greeks, and `gaps`, for example:

```json
"gaps": [{"from": "2026-12-22T09:15", "to": "2026-12-22T10:02", "reason": "strike too far from the market"}]
```

**Check `gaps` before you trust a backtest.** The gateway never fills in or estimates a price; it lists each missing period in IST (`to` is exclusive) with the reason:

| Reason | Meaning |
|---|---|
| `strike too far from the market` | Dhan has data for 10 strikes on each side of the market for the nearest weekly and the nearest monthly expiry, and 3 strikes for the two after them (10 until 25 November 2025). Data returns when the market does. |
| `no trade in Dhan's data` | Dhan shows no trade in the contract. It repeats the last price in many such minutes; the gateway leaves that out. Minutes without a trade inside a candle that has others are not listed. |
| `expiry too far away` | Dhan has only the three nearest weekly and monthly expiries. |
| `cannot tell this expiry from others in Dhan's data` | FINNIFTY or SENSEX before the contract is the nearest expiry, see below. |
| `no data from Dhan` | Nothing shows what happened to the contract. |
| `trading hours not known` | A special session whose hours the exchanges had not announced when this version was released. |

- **The right contract:** Dhan's data does not say which expiry it shows, and Dhan skips expiries that nobody traded that day when it counts "the second-nearest". We compared this with the daily files of NSE and BSE for every trading day from January 2022 to 24 December 2026: every NIFTY and BANKNIFTY expiry Dhan covers traded every day, and so did the nearest expiry of FINNIFTY and SENSEX. Dhan's data then matched those files on all of the random and special days we checked. Later FINNIFTY and SENSEX expiries did not, and their data can be another contract's; the gateway leaves those days out. Expiries that the exchanges moved are listed under their final date.
- **How exact:** volumes were within 1% of the exchange's on all days we compared without other gaps, and mostly equal. Dhan's candles now and then miss a few trades, so a day's high or low can differ from the exchange's.
- **Contracts:** NIFTY, BANKNIFTY and FINNIFTY since 2022, SENSEX since May 2023. If the expiry was not one, the error names the nearest ones.
- **Days:** finished days only, at most 14 (calendar) days per request. A day takes 1 to 21 requests to Dhan, so an uncached fortnight takes about 10 seconds, or up to 45 where trading is thin, and longer when other requests run; the rate limiter is shared with the other candle routes. What Dhan sent is cached for `CACHE_OHLC_TTL` and shared by neighbouring strikes. If a client gives up waiting, ask again: the days already fetched are kept. The gateway runs two of these requests at a time and answers further ones with 429.
- **Volatility and greeks** are computed from the candle's close with Black-Scholes, an interest rate of 10% (which reproduces Dhan's own figures on most days) and expiry at 15:30, in the units of the live chain. They are `null` when the price has no valid volatility (below its exercise value, as deep in-the-money options often are), and when the last trade was after 15:30, when options trade on but the index has stopped. Since August 2026 that includes the last 60-minute candle.
- Dhan's [API terms](https://dhan.co/download-centre-pdf/DhanHQ_terms_and_conditions.pdf) (section 7) restrict collecting its data for purposes other than using Dhan. The gateway keeps no archive; check the terms before you build one.
