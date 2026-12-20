"""Optional dated issuer context for a saved calendar IV snapshot."""
from __future__ import annotations

from datetime import date
from urllib.parse import urlsplit
from typing import Any


class ContextError(ValueError):
    """Context is separate from quotes. Invalid context does not hide scan results."""


def checked_date(value: Any) -> date:
    if not isinstance(value, str):
        raise ContextError('Expected an ISO date.')
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise ContextError('Expected an ISO date.') from exc
    if day.isoformat() != value:
        raise ContextError('Expected YYYY-MM-DD.')
    return day


def checked_string(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ContextError('Expected short, single-line text.')
    return value.strip()


def checked_url(value: Any) -> str:
    url = checked_string(value, 1024)
    if any(c.isspace() for c in url) or '\\' in url:
        raise ContextError('Source links must be HTTPS URLs.')
    try:
        parts = urlsplit(url)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
            raise ContextError('Source links must be HTTPS URLs without credentials.')
    except ValueError as exc:
        raise ContextError('Source links must be HTTPS URLs.') from exc
    return url


def check_context(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or type(raw.get('version')) is not int or raw['version'] != 1:
        raise ContextError('Expected ticker context version 1.')
    as_of = checked_date(raw.get('checked_on'))
    entries = raw.get('tickers')
    if not isinstance(entries, dict) or len(entries) > 100:
        raise ContextError('Expected a ticker context mapping with at most 100 symbols.')
    tickers = {}
    for symbol, data in entries.items():
        if not isinstance(data, dict):
            raise ContextError('Expected ticker context metadata.')
        result: dict[str, Any] = {}
        for kind in ('earnings', 'news'):
            values = data.get(kind, [])
            if not isinstance(values, list) or len(values) > 20:
                raise ContextError('Expected a list of at most 20 records per category.')
            result[kind] = []
            for item in values:
                if not isinstance(item, dict):
                    raise ContextError('Expected a source record.')
                row = {'date': checked_date(item.get('date')), 'title': checked_string(item.get('title'), 160),
                       'source': checked_string(item.get('source'), 80), 'url': checked_url(item.get('url'))}
                if kind == 'earnings':
                    if item.get('status') not in ('confirmed', 'estimate'):
                        raise ContextError('Earnings status must be confirmed or estimate.')
                    if item.get('session') not in ('before open', 'after close', 'time unknown'):
                        raise ContextError('Earnings session must be before open, after close or time unknown.')
                    row.update(status=item['status'], session=item['session'])
                elif row['date'] > as_of:
                    raise ContextError('News publication cannot be after the context check date.')
                result[kind].append(row)
            result[kind].sort(key=lambda row: row['date'], reverse=kind == 'news')
        tickers[checked_string(symbol, 24)] = result
    return {'checked_on': as_of, 'tickers': tickers}


def relative_to_expiries(day: date, pair: dict[str, Any] | None) -> str:
    if pair is None:
        return 'No matched pair to compare'
    front = checked_date(pair.get('front_expiry'))
    back = checked_date(pair.get('back_expiry'))
    if day == front or day == back:
        return 'On an expiry date · check event time and option settlement'
    if day < front:
        return 'Before both expiries'
    if day > back:
        return 'After both expiries'
    return 'Between the matched expiries'
