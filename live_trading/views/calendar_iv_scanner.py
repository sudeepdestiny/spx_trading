"""Offline calendar IV scanner. Standard library only; no broker/network code."""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import json
import math
from pathlib import Path
import sys
from typing import Any, Protocol


class SnapshotSource(Protocol):
    """A source supplies normalized observations only, never trading operations."""
    def read(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class JsonSnapshot:
    path: Path

    def read(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding='utf-8'))


@dataclass(frozen=True)
class Settings:
    front: int = 21
    back: int = 49
    tolerance: int = 10
    max_age: int = 90
    max_skew: int = 15
    flat_pp: float = 0.10
    min_history: int = 126
    right: str = 'both'
    allow_nonlive: bool = False

    def __post_init__(self):
        if not (0 < self.front < self.back and self.tolerance >= 0
                and 0 <= self.max_skew <= self.max_age and math.isfinite(self.flat_pp)
                and self.flat_pp >= 0 and 2 <= self.min_history <= 252
                and self.right in ('C', 'P', 'both')):
            raise ValueError('Invalid scan settings; see --help and README.')


def stamp(raw: str) -> datetime:
    value = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    if value.utcoffset() is None:
        raise ValueError('Quote and snapshot times require an explicit UTC offset.')
    return value


def numeric(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def valid_iv(raw: Any) -> float | None:
    value = numeric(raw)
    return value if value is not None and 0 < value <= 10 else None


def iv_rank(index: dict[str, Any] | None, trade_date: date, minimum: int) -> dict[str, Any]:
    out = dict(iv_rank=None, rank_observations=0, rank_latest_history=None,
               rank_benchmark=None, rank_status='benchmark missing')
    if not index:
        return out
    now = index['current']
    out['rank_benchmark'] = now['basis']
    current_iv = valid_iv(now.get('iv'))
    age = (trade_date - date.fromisoformat(now['date'])).days
    if not now['basis'] or current_iv is None or age not in (0, 1, 2, 3):
        out['rank_status'] = 'current benchmark missing, future-dated or stale'
        return out
    current_date = date.fromisoformat(now['date'])
    days: dict[date, float] = {}
    for bar in index.get('history', []):
        d = date.fromisoformat(bar['date'])
        v = valid_iv(bar.get('iv'))
        if not (current_date.toordinal() - 370 <= d.toordinal() < current_date.toordinal()
                and v is not None and bar['basis'] == now['basis']):
            continue
        if d in days and days[d] != v:
            out['rank_status'] = 'conflicting historical benchmark observations'
            return out
        days[d] = v
    selected = sorted(days)[-252:]
    out['rank_observations'] = len(selected)
    if selected:
        out['rank_latest_history'] = selected[-1].isoformat()
    if len(selected) < minimum:
        out['rank_status'] = 'insufficient comparable history'
        return out
    if (current_date - selected[-1]).days > 7:
        out['rank_status'] = 'historical benchmark is stale'
        return out
    vals = [days[d] for d in selected] + [current_iv]
    lo, hi = min(vals), max(vals)
    if hi == lo:
        out['rank_status'] = 'historical range is flat'
        return out
    out.update(iv_rank=round(100 * (current_iv - lo) / (hi - lo), 2), rank_status='ok')
    return out


def event_info(entry: dict[str, Any], front: date, back: date) -> dict[str, Any]:
    events = sorted(({'date': event['date'], 'name': event['name'],
                      'boundary': event['date'] in (front.isoformat(), back.isoformat())}
                     for event in entry.get('events', [])
                     if front <= date.fromisoformat(event['date']) <= back),
                    key=lambda e: (e['date'], e['name']))
    coverage = entry.get('event_coverage')
    complete = bool(coverage and coverage.get('source') and
                    date.fromisoformat(coverage['start']) <= front and
                    date.fromisoformat(coverage['through']) >= back)
    return {'events': events, 'event_status': ('listed' if events else 'none listed')
            if complete else ('listed; coverage incomplete' if events else 'unknown'),
            'event_source': coverage.get('source') if coverage else None}


def quote_values(q: dict[str, Any], as_of: datetime, settings: Settings,
                 synthetic: bool) -> tuple[tuple[float, float, float, datetime, datetime] | None, str]:
    state = q.get('state')
    if synthetic and state != 'synthetic':
        return None, 'non-synthetic tick in demo snapshot'
    allowed = {'synthetic'} if synthetic else (
        {'live', 'frozen', 'delayed', 'delayed-frozen'} if settings.allow_nonlive else {'live'})
    if state not in allowed:
        return None, 'missing or disallowed data state'
    bid, ask, iv = numeric(q.get('bid')), numeric(q.get('ask')), valid_iv(q.get('iv'))
    if bid is None or ask is None or not 0 < bid <= ask:
        return None, 'missing, nonpositive or crossed bid/ask'
    if iv is None or not q.get('iv_basis'):
        return None, 'missing or invalid IV or IV basis'
    if not q.get('quote_at') or not q.get('iv_at'):
        return None, 'missing bid/ask or IV timestamp'
    qt, it = stamp(q['quote_at']), stamp(q['iv_at'])
    ages = [(as_of - ts).total_seconds() for ts in (qt, it)]
    if min(ages) < 0 or max(ages) > settings.max_age:
        return None, 'stale or future-dated quote/IV'
    return (bid, ask, iv, qt, it), ''


def scan(source: SnapshotSource, settings: Settings) -> list[dict[str, Any]]:
    doc = source.read()
    if doc.get('schema_version') != 1 or doc.get('source_kind') not in ('synthetic', 'recorded'):
        raise ValueError('Expected schema_version=1 and source_kind=synthetic or recorded.')
    synthetic = doc['source_kind'] == 'synthetic'
    batch_as_of = stamp(doc['as_of'])
    rows = []
    seen = set()
    for entry in doc['watchlist']:
        symbol, series = entry['symbol'], entry['series']
        as_of = stamp(entry['captured_at']) if 'captured_at' in entry else batch_as_of
        if as_of > batch_as_of:
            raise ValueError('Per-symbol capture time cannot follow the end of the batch.')
        if not symbol or not series or (symbol, series) in seen:
            raise ValueError('Watchlist requires unique, nonempty symbol/series pairs.')
        seen.add((symbol, series))
        trade_date = date.fromisoformat(entry['trade_date'])
        rank = iv_rank(entry.get('rank_index'), trade_date, settings.min_history)
        spot = numeric(entry.get('spot'))
        for right in ('C', 'P') if settings.right == 'both' else (settings.right,):
            base = dict(symbol=symbol, series=series, right=right,
                        source_kind=doc['source_kind'], snapshot_at=as_of.isoformat(),
                        trade_date=trade_date.isoformat(), spot=spot, **rank)
            if spot is None or spot <= 0 or not entry.get('spot_at'):
                rows.append(dict(base, status='skipped', reason='missing spot or spot timestamp'))
                continue
            spot_time = stamp(entry['spot_at'])
            if not 0 <= (as_of - spot_time).total_seconds() <= settings.max_age:
                rows.append(dict(base, status='skipped', reason='stale or future-dated spot'))
                continue
            chain: dict[date, dict[Decimal, dict[str, Any]]] = {}
            for q in entry.get('options', []):
                if q['series'] != series or q['right'] != right:
                    continue
                expiry = date.fromisoformat(q['expiry'])
                strike = Decimal(str(q['strike']))
                if expiry <= trade_date or not strike.is_finite() or strike <= 0:
                    continue
                at_expiry = chain.setdefault(expiry, {})
                if strike in at_expiry:
                    raise ValueError(f'{symbol}: duplicate quote for one expiry, strike, right and series; resolve upstream.')
                at_expiry[strike] = q
            dte = lambda expiry: (expiry - trade_date).days
            pairs = [(f, b) for f in chain for b in chain if f < b
                     and abs(dte(f) - settings.front) <= settings.tolerance
                     and abs(dte(b) - settings.back) <= settings.tolerance
                     and chain[f].keys() & chain[b].keys()]
            if not pairs:
                rows.append(dict(base, status='skipped', reason='no expiry pair in DTE bands with a common strike'))
                continue
            front, back = min(pairs, key=lambda pair: (abs(dte(pair[0]) - settings.front)
                                                       + abs(dte(pair[1]) - settings.back), *pair))
            strike = min(chain[front].keys() & chain[back].keys(),
                         key=lambda k: (abs(k - Decimal(str(spot))), k))
            fq, bq = chain[front][strike], chain[back][strike]
            base.update(front_expiry=front.isoformat(), back_expiry=back.isoformat(),
                        front_dte=dte(front), back_dte=dte(back), strike=str(strike),
                        front_state=fq.get('state'), back_state=bq.get('state'),
                        **event_info(entry, front, back))
            f, ferr = quote_values(fq, as_of, settings, synthetic)
            b, berr = quote_values(bq, as_of, settings, synthetic)
            if f is None or b is None:
                reason = '; '.join(f'{leg}: {err}' for leg, err in (('front', ferr), ('back', berr)) if err)
            elif fq['state'] != bq['state'] or fq['state'] != entry.get('spot_state'):
                reason = 'front, back and spot market-data states differ'
            elif fq['iv_basis'] != bq['iv_basis']:
                reason = 'front and back IV bases differ'
            else:
                ticks = (*f[3:], *b[3:], spot_time)
                reason = ('spot and leg observations are too far apart in time'
                          if (max(ticks) - min(ticks)).total_seconds() > settings.max_skew else '')
            if reason:
                rows.append(dict(base, status='skipped', reason=reason))
                continue
            # Both legs passed validation. Positive front - back is backwardation.
            assert f is not None and b is not None
            gap = round(100 * (f[2] - b[2]), 8)
            curve = ('flat' if abs(gap) <= settings.flat_pp else
                     'backwardation' if gap > 0 else 'contango')
            rows.append(dict(base, status='compared', reason='', iv_basis=fq['iv_basis'],
                front_quote_at=f[3].isoformat(), front_iv_at=f[4].isoformat(),
                back_quote_at=b[3].isoformat(), back_iv_at=b[4].isoformat(),
                front_bid=f[0], front_ask=f[1], back_bid=b[0], back_ask=b[1],
                front_iv_pct=round(100 * f[2], 6), back_iv_pct=round(100 * b[2], 6),
                front_minus_back_iv_pp=round(gap, 6), term_structure=curve,
                long_calendar_crossing_cost_points=round(b[1] - f[0], 8)))
    return rows


def csv_value(value: Any) -> Any:
    if isinstance(value, list):
        return json.dumps(value, separators=(',', ':'))
    if isinstance(value, str) and (value.startswith(('\t', '\r', '\n'))
                                   or value.lstrip().startswith(('=', '+', '-', '@'))):
        return "'" + value  # avoid interpreting snapshot strings as spreadsheet formulas
    return value


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('snapshot', type=Path, help='Normalized local JSON (see README).')
    p.add_argument('--front', type=int, default=21, help='Target front days to expiry (default 21).')
    p.add_argument('--back', type=int, default=49, help='Target back days to expiry (default 49).')
    p.add_argument('--tolerance', type=int, default=10, help='Calendar days either side of each DTE target.')
    p.add_argument('--right', choices=['C', 'P', 'both'], default='both')
    p.add_argument('--max-age', type=int, default=90, help='Max age in seconds at snapshot capture.')
    p.add_argument('--max-skew', type=int, default=15, help='Max seconds between spot and leg observations.')
    p.add_argument('--flat-pp', type=float, default=.10, help='Flat band in IV percentage points.')
    p.add_argument('--min-history', type=int, default=126, help='Minimum prior comparable daily records.')
    p.add_argument('--allow-nonlive', action='store_true', help='Allow labelled delayed/frozen recorded snapshots.')
    p.add_argument('--format', choices=['json', 'csv'], default='json')
    a = p.parse_args(argv)
    try:
        settings = Settings(a.front, a.back, a.tolerance, a.max_age, a.max_skew,
                            a.flat_pp, a.min_history, a.right, a.allow_nonlive)
        rows = scan(JsonSnapshot(a.snapshot), settings)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ArithmeticError) as exc:
        p.exit(2, f'Scan rejected the input: {exc}\n')
    if a.format == 'json':
        print(json.dumps(rows, indent=2, allow_nan=False))
    elif rows:
        cols = list(dict.fromkeys(k for row in rows for k in row))
        writer = csv.DictWriter(sys.stdout, fieldnames=cols)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: csv_value(v) for k, v in row.items()})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
