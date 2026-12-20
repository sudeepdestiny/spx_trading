# Calendar IV Watchlist Scanner

**Local dashboard, with an optional one-shot IBKR quote capture.** The default sample uses fictional option quotes. Nothing connects on launch. No server deployment, credentials, account/position requests, or order functions. The CLI scanner never makes a network connection.

## Open the Streamlit dashboard

From the repository root, in a Python 3.10+ virtual environment:

```sh
python -m pip install -r live_trading/views/calendar_iv_requirements.txt
python -m streamlit run live_trading/views/view_calendar_iv_scanner.py --server.address 127.0.0.1 --browser.gatherUsageStats false --client.toolbarMode minimal
```

Open the local URL Streamlit prints. The AAPL/MSFT preview loads automatically. Its options, strikes and IV are fictional and its curated earnings/news records are dated and sourced separately. Choose Synthetic scanner QA for the original fictional-symbol fixture. Change expiry targets and option type in the sidebar, inspect both quotes and the event status for a pair, or download the results and skip reasons as CSV. Choose **Saved JSON snapshot** to scan your own version 1 file locally (up to 5 MB). A recorded snapshot is never shown as live now. Don't commit real snapshots or use this preview as a public app. There is no sign-in or order capability. Only the explicitly started local IBKR mode uses a socket.

### Monday: capture from your own already-authorized TWS or IB Gateway

1. Start the dashboard **on the same machine** as your already authenticated, intended IBKR API session. This build only connects to `127.0.0.1`; never open a broker port to the internet, restart a trading Gateway, or start a duplicate IBKR login. If your session cannot be shared safely, stop. Do not change a production trader's Gateway settings. If using an independent data-only session, keep it in broker Read-Only API mode. No broker password, token, approval prompt, login operation, or connection to remote hosts is handled by the dashboard.
2. During the regular U.S. equity session (New York 09:30–16:00, subject to IBKR's reported liquid hours), choose **IBKR live capture (local)**. Default watchlist is AAPL and MSFT; enter up to five standard US stock/ETF symbols. SPX/SPXW and adjusted option series are not supported in this mode. Choose option type and DTE targets (default 21/49 ±10 calendar days).
3. Enter the actual loopback API port shown in your authorized session and an allocated, unused **nonzero and non-master** client ID. The dashboard cannot determine the configured master ID or reserve a client ID for you. Confirm five spare market-data lines and click **Capture live IBKR quotes**. Check that live underlying and US options data (OPRA) are available to that username. If you see a missing entitlement, collision, port error, closed session or skip, do not toggle the live trader's setup or substitute delayed data.
4. The dashboard processes one symbol at a time, with at most five simultaneous streaming quote requests (underlying plus up to four legs), at most 20 outbound messages per second, and a 150-second batch budget after connection. It checks regular and contract-specific liquid hours, qualifies standard SMART USD 100-multiplier options against the same underlying conId and trading class, and checks up to three candidate expiry pairs and three near-spot strikes. If Calls and puts is selected, both rights must qualify and return usable quotes; select one side to check it separately. The spot is the underlying bid/ask midpoint. It cancels only its own subscriptions and disconnects. No pacing/collision retry, no regulatory snapshots, no account/position/order/margin requests.
5. A live tick requires an explicit IBKR live data state, positive uncrossed bid/ask, a fresh quote update after the initial packet, and same-method model IV for both legs. Timestamp labels show **local receipt times**, not exchange times or a guarantee that a quote is executable. The default 90-second age and 15-second skew gates apply as of each ticker's capture, and those are the maximum tolerances in live mode. No model IV, quiet/sparse quotes, delayed/frozen ticks, unknown state or partial contracts can mean a skipped row. The results are a **saved capture**, not a continuously live table. The collector has mock/protocol and offline UI coverage; it has not been operated against IBKR or checked for your entitlements. Review the quotes in TWS on your first run. IV rank is blank because this collector requests no historical benchmark. Earnings estimates and news are curated as of the shown date for AAPL/MSFT only, not updated automatically. Keep real quotes and exported files private and out of GitHub.

Offline verification from `live_trading/views`:

```sh
python -m unittest -v test_calendar_iv_scanner test_calendar_iv_context test_calendar_iv_ibkr
```

### Optional earnings and news context

A version 1 snapshot may include `ticker_context`: `{"version": 1, "checked_on": "YYYY-MM-DD", "tickers": {"AAPL": {"earnings": [], "news": []}}}`. Each item contains `date`, `title`, `source` and an `https` `url`. Earnings additionally require `status` (`estimate` or `confirmed`, only use `confirmed` with an issuer announcement) and `session` (`before open`, `after close`, or `time unknown`). News dates are publication dates, never automatic option catalysts. This metadata is not fetched or verified by the app. It does not affect quote matching, optional event coverage, IV rank or CSV output. The dashboard flags an included earnings date relative to the selected pair's calendar dates; on an expiry date, check the actual release and settlement times. Update the context independently of quote capture. Missing or invalid context is not evidence of no events. No price data or feeds are bundled other than synthetic examples.

Rebuild the AAPL/MSFT example after refreshing the curated context, from `live_trading/views`:

```sh
python make_calendar_iv_demo.py --equities > calendar_iv_equity_demo.json
```

## Run the scanner without Streamlit

Python 3.10 or newer. The command-line scanner needs no dependencies beyond the standard library.

```sh
python calendar_iv_scanner.py calendar_iv_demo_snapshot.json --right C
python calendar_iv_scanner.py calendar_iv_demo_snapshot.json --format csv > calendar_scan.csv
python -m unittest -v test_calendar_iv_scanner
```

Run these examples from `live_trading/views`. `make_calendar_iv_demo.py` regenerates the synthetic snapshot. `python calendar_iv_scanner.py --help` lists the settings. Example custom target: `--front 14 --back 35 --tolerance 7`. By default the scanner will compare calls and puts separately, report 21- and 49-calendar-day targets with a 10-day tolerance on each, and include all matched rows. These are review defaults, not prescribed entry rules.

| Synthetic call | Front IV | Back IV | Front minus back | Term structure | IV rank | Events |
| --- | ---: | ---: | ---: | --- | ---: | --- |
| DEMO_A | 25% | 21% | +4 points | Backwardation | 50 | One invented event |
| DEMO_B | 19% | 23% | -4 points | Contango | 50 | None listed, synthetic coverage |
| DEMO_C | 20% | 20% | 0 points | Flat | Unavailable | Unknown |

The demo also contains a deliberately stale DEMO_C put; the scanner reports why it was skipped rather than selecting another strike or filling the gap with a last price.

## What the scanner measures

- **Matched calendar legs:** For each ticker, series and option right, find distinct expiration dates in the two configured target bands with at least one common strike. Minimize the combined absolute miss from the target DTEs; break expiry ties with the earliest front then earliest back. Choose the common strike nearest the spot, with a lower-strike tiebreak. The `series` identifies a compatible underlying, trading class, multiplier, settlement and currency; it must be resolved by the data supplier. Never combine a call with a put or SPX AM-settled with SPXW PM-settled contracts. No 0DTE selection in this build.
- **Quote/IV checks:** Both legs need positive, uncrossed bid/ask, a valid positive decimal IV and the same IV basis. Spot and legs must have the same data state. Quote and IV observations must be at most 90 seconds old when the snapshot was captured, with at most 15 seconds between the oldest and newest observation (both configurable). Use the older of the bid and ask receipt times as the supplied `quote_at`. Missing, future, stale, crossed and mixed-state observations are excluded, and the scanner explains why. It does not silently fall back to another strike after quote validation. Synthetic demo records have a separate state. Recorded snapshots default to accepting only ticks labelled live at collection; `--allow-nonlive` adds explicitly labelled delayed/frozen records but never mixes states. A saved snapshot is not live on replay.
- **Term structure:** `100 × (front IV - back IV)` gives IV percentage points. Positive is backwardation; negative is contango; within ±0.10 points by default is flat. These labels describe the selected legs, not whether a trade is good. The output includes both quotes, each leg's IV, capture times and state, and the illustrative cost in quote points of crossing both single-leg quotes (`back ask - front bid`). This isn't a quoted spread price, order, fill estimate, or dollar cost. It excludes fees, sizes and execution risk.
- **IV rank:** Separate from the calendar legs. Compare the current underlying-level daily IV benchmark with up to 252 prior unique daily readings of the **same basis** from the prior 370 calendar days. `100 × (current - min) / (max - min)`, including current in min/max. The current benchmark must be at most three calendar days old, and the latest historical benchmark at most seven calendar days before it. Require at least 126 prior observations by default. Flat ranges, stale records, missing comparable history and conflicting daily duplicates get a blank rank and a reason. Do not use either leg's IV as the underlying benchmark. A production benchmark should use a documented like-for-like definition across history and current observation, for example a consistent 30-day series from one source.
- **Events:** Report supplied ticker events between expiration dates, inclusive, and flag events on either expiry boundary. `none listed` is not a guarantee: it requires a named source that claims full coverage of that window. Otherwise absence is `unknown`. No event feed, exchange calendar or event-time-versus-settlement validation is built in. Supply earnings and relevant macro/index events; check dates against the actual time and settlement schedule before relying on a boundary result.

## Snapshot contract (version 1)

| Location | Required to scan | Meaning |
| --- | --- | --- |
| Top level | `schema_version`, `source_kind`, `as_of`, `watchlist` | Version `1`; `synthetic` or `recorded`; capture end time with UTC offset; array of entries. |
| Watchlist entry | `symbol`, `series`, `trade_date`, `spot`, `spot_at`, `spot_state`, `options` | One unique `(symbol, series)`; normalized exchange-local trade date `YYYY-MM-DD`; observed underlying price, timestamp and provider state. |
| Optional per-symbol timing | `captured_at` | Capture time with UTC offset, not after the batch `as_of`; freshness is checked at each symbol's capture time when supplied. |
| Option | `series`, `expiry`, `strike`, `right`, `bid`, `ask`, `iv`, `iv_basis`, `state`, `quote_at`, `iv_at` | Strike as decimal string (one resolved contract per key); `C` or `P`; decimal IV (`0.25` for 25%); one method label per comparable set, e.g. IBKR model IV. All timestamps require offsets. |
| Optional `rank_index` | `current`, `history` | Current object and history array with `date`, decimal `iv`, and `basis` per observation. Exact same basis label for comparable observations; the supplier is responsible for ensuring the methods really match. |
| Optional events | `events`, `event_coverage` | `events`: objects with `date` and `name`; `event_coverage`: date `start`, date `through`, and named `source`. |

State values: `live`, `delayed`, `frozen`, `delayed-frozen`, or `synthetic`. Unknown/unconfirmed state should be normalized to `unknown` and will not be compared. Broker sentinel values must become null before export; the scanner separately excludes nonfinite numbers and IV outside `(0, 10]`. Timestamp freshness is relative to the captured snapshot, not the current wall clock. A later adapter must discard queued/stale ticks and normalize provider timestamps or label local receipt times honestly; do not infer exchange timestamps from receipt time. The input must contain one resolved quote per contract: duplicate normalized keys stop the scan rather than choosing an arbitrary quote. Invalid input exits with code 2. JSON preserves values; CSV neutralizes formula-like text for spreadsheet use.

### Official IBKR references

- [Option chains and contract qualification](https://www.interactivebrokers.com/docs/tws-api/doc/contracts/option-chains)
- [Options and Greeks callback](https://www.interactivebrokers.com/docs/tws-api/doc/md/option-greeks.md)
- [Live, frozen, and delayed modes](https://www.interactivebrokers.com/docs/tws-api/doc/md/delayed-data.md)
- [API setup, master client ID, and read-only mode](https://interactivebrokers.github.io/tws-api/initial%5Fsetup.html)
- [Market data entitlements and line limits](https://interactivebrokers.github.io/tws-api/market%5Fdata.html)
