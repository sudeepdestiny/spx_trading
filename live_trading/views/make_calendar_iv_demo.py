"""Print a wholly invented scanner snapshot. No live quotes, tickers or events."""
from datetime import date, timedelta
import json
from pathlib import Path
import sys


def demo():
    today = date(2026, 12, 18)
    basis = 'DEMO fixed-tenor benchmark/method v1'
    history = []
    d = today - timedelta(days=1)
    while len(history) < 252:
        if d.weekday() < 5:  # invented observations, not an exchange calendar
            history.append(dict(date=str(d), iv=(15 + (len(history) % 11)) / 100, basis=basis))
        d -= timedelta(days=1)
    out = []
    for s, front_iv, back_iv in [('DEMO_A', .25, .21), ('DEMO_B', .19, .23), ('DEMO_C', .20, .20)]:
        qs = []
        for right in ('C', 'P'):
            for days, vol, bid in [(21, front_iv, 2.50), (49, back_iv, 3.90)]:
                for strike in (95, 100, 105):
                    qs.append(dict(series='DEMO_STD_USD_100_PM', expiry=str(today + timedelta(days=days)),
                                   strike=str(strike), right=right, bid=bid, ask=bid+.20, iv=vol,
                                   iv_basis='DEMO model', state='synthetic',
                                   quote_at='2026-12-18T15:10:00Z', iv_at='2026-12-18T15:10:01Z'))
        event = [dict(date='2027-01-26', name='Invented event')] if s == 'DEMO_A' else []
        bench = dict(current=dict(date=str(today), iv=.20, basis=basis), history=history) if s != 'DEMO_C' else None
        base = dict(symbol=s, series='DEMO_STD_USD_100_PM', spot=101.25, trade_date=str(today),
                    spot_at='2026-12-18T15:10:02Z', spot_state='synthetic', events=event,
                    options=qs, rank_index=bench)
        if s != 'DEMO_C':
            base['event_coverage'] = dict(start='2027-01-01', through='2027-03-01', source='synthetic fixture only')
        # DEMO_C P: stale front quote for ATM, intentionally not replaced by another strike.
        if s == 'DEMO_C':
            for q in qs:
                if q['right'] == 'P' and q['strike'] == '100' and q['expiry'] == '2027-01-08':
                    q['quote_at'] = '2026-12-18T14:00:00Z'
        out.append(base)
    return dict(schema_version=1, source_kind='synthetic', as_of='2026-12-18T15:10:05Z', watchlist=out)


def equity_demo():
    """Real ticker labels and curated context; all quote data is invented."""
    doc = demo()
    doc['watchlist'] = doc['watchlist'][:2]
    for entry, symbol, spot, strike_offset in zip(doc['watchlist'], ('AAPL', 'MSFT'), (251.25, 501.25), (150, 400)):
        entry.update(symbol=symbol, spot=spot, series='DEMO_USD_100_PM', events=[], rank_index=None)
        entry.pop('event_coverage', None)
        for option in entry['options']:
            option.update(series=entry['series'], strike=str(int(option['strike']) + strike_offset))
    context_path = Path(__file__).with_name('calendar_iv_equity_context.json')
    doc['ticker_context'] = json.loads(context_path.read_text(encoding='utf-8'))
    return doc


if __name__ == '__main__':
    print(json.dumps(equity_demo() if '--equities' in sys.argv[1:] else demo(), indent=2))
