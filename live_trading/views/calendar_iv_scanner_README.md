# Calendar IV Watchlist Scanner

**Review build. Offline only.** Run it with the included synthetic snapshot or a local JSON snapshot that follows the contract below. The scanner does not connect to IBKR or any other network, accept credentials, read positions, or contain order functions. Nothing in this package is deployed. Samples and event names are fictional.

## Open the Streamlit dashboard

From the repository root, in a Python 3.10+ virtual environment:

```sh
python -m pip install 'streamlit>=1.65,<2'
python -m streamlit run live_trading/views/view_calendar_iv_scanner.py --server.address 127.0.0.1 --browser.gatherUsageStats false --client.toolbarMode minimal
```

Open the local URL Streamlit prints. The synthetic demo loads automatically. Change expiry targets and option type in the sidebar, inspect both quotes and the event status for a pair, or download the results and skip reasons as CSV. Choose **Saved JSON snapshot** to scan your own version 1 file locally (up to 5 MB). A recorded snapshot is never shown as live now. Don't commit real snapshots or use this preview as a public app. It has no sign-in, broker connection, or order capability.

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
| Option | `series`, `expiry`, `strike`, `right`, `bid`, `ask`, `iv`, `iv_basis`, `state`, `quote_at`, `iv_at` | Strike as decimal string (one resolved contract per key); `C` or `P`; decimal IV (`0.25` for 25%); one method label per comparable set, e.g. IBKR model IV. All timestamps require offsets. |
| Optional `rank_index` | `current`, `history` | Current object and history array with `date`, decimal `iv`, and `basis` per observation. Exact same basis label for comparable observations; the supplier is responsible for ensuring the methods really match. |
| Optional events | `events`, `event_coverage` | `events`: objects with `date` and `name`; `event_coverage`: date `start`, date `through`, and named `source`. |

State values: `live`, `delayed`, `frozen`, `delayed-frozen`, or `synthetic`. Unknown/unconfirmed state should be normalized to `unknown` and will not be compared. Broker sentinel values must become null before export; the scanner separately excludes nonfinite numbers and IV outside `(0, 10]`. Timestamp freshness is relative to the captured snapshot, not the current wall clock. A later adapter must discard queued/stale ticks and normalize provider timestamps or label local receipt times honestly; do not infer exchange timestamps from receipt time. The input must contain one resolved quote per contract: duplicate normalized keys stop the scan rather than choosing an arbitrary quote. Invalid input exits with code 2. JSON preserves values; CSV neutralizes formula-like text for spreadsheet use.

## Proposed IBKR data adapter (not implemented or tested)

1. Resolve the configured watchlist conIds on an authorized quote-only route, qualify the desired trading class, currency, settlement and multiplier. Request chain metadata with `reqSecDefOptParams`, then qualify the specific contracts; the expiry/strike lists do not prove each combination exists.
2. Request quotes and Greeks for the underlying and limited, qualified options. Use bid/ask and the same IV method on both legs, such as IBKR **model** IV. Keep the spot, quote, IV, market-data type, and timestamp channel distinct. Use the provider's returned live/delayed/frozen state, not the requested mode alone; reject missing/comparison-incompatible ticks. Real-time subscriptions for both underlying and option matter for Greeks. Respect pacing and shared quote-line limits; end only the scanner's own market-data subscriptions. Never request positions, account data, margin previews or order access. Do not change the production trader's session, client IDs or Gateway settings.
3. Populate matching historical and current daily underlying IV, and wire a named event source with coverage tracking. Keep recorded inputs private. Before any live rollout, verify entitlement, data state, timestamp and contract identity against known quotes on an explicitly approved route. Do not add this to the existing directly reachable Streamlit app until the access issue is resolved.

### References checked for the integration design

- [IBKR: Option chains and contract qualification](https://www.interactivebrokers.com/docs/tws-api/doc/contracts/option-chains)
- [IBKR: Options and Greeks callback](https://www.interactivebrokers.com/docs/tws-api/doc/md/option-greeks)
- [IBKR: Streaming market-data entitlements and limits](https://interactivebrokers.github.io/tws-api/market%5Fdata.html)

Before approval for a live integration: confirm the watchlist and contract series (SPXW is a different selection from AM-settled SPX), DTE bands, quote freshness, preferred underlying IV benchmark and event feed, and the protected access route. No live scan, signal performance, or event coverage has been validated.
