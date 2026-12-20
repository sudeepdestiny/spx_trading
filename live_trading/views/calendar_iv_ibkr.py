"""One-shot, live-only IBKR market-data capture for standard US equity options.

Uses the low-level client deliberately: no high-level account synchronization,
order calls, regulatory snapshots, or connection retries. Loopback only.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
import math
import re
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

from calendar_iv_scanner import Settings

NY = ZoneInfo('America/New_York')
HOST = '127.0.0.1'
MAX_TICKERS = 5
MAX_PAIR_CHOICES = 3
MAX_STRIKES = 3
BATCH_SECONDS = 150
BLOCKING_ERRORS = {100, 101, 326, 502, 504, 507, 1100, 1300}
INFO_CODES = {1101, 1102, 2104, 2106, 2107, 2108, 2158}
LIVE_BID, LIVE_ASK, LIVE_MODEL_IV = 1, 2, 13
DELAYED_PRICE_TYPES = {66, 67, 68}
DELAYED_COMPUTATION_TYPES = {80, 81, 82, 83}
_CAPTURE = Lock()


class CaptureError(RuntimeError):
    pass


class StopBatch(CaptureError):
    """A connection, capacity, or API issue; no more requests on this client."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def watchlist(raw: str) -> list[str]:
    values = list(dict.fromkeys(s.strip().upper() for s in raw.replace('\n', ',').split(',') if s.strip()))
    if not 1 <= len(values) <= MAX_TICKERS or any(not re.fullmatch(r'[A-Z][A-Z0-9]{0,7}', s) for s in values):
        raise CaptureError(f'Enter 1–{MAX_TICKERS} US stock or ETF symbols, separated by commas (letters and digits only).')
    return values


def require_regular_session(now: datetime) -> None:
    ny = now.astimezone(NY)
    if ny.weekday() >= 5 or not time(9, 30) <= ny.time() < time(16):
        raise CaptureError('Live equity capture only runs on weekdays from 09:30 to 16:00 New York time, during the broker-reported liquid session.')


def in_liquid_hours(details: Any, now: datetime) -> bool:
    try:
        local = now.astimezone(ZoneInfo(details.timeZoneId))
        for bounds in details.liquidHours.split(';'):
            if '-' not in bounds or 'CLOSED' in bounds:
                continue
            left, right = bounds.split('-', 1)
            if ':' not in right:
                right = left.split(':', 1)[0] + ':' + right
            start, end = (datetime.strptime(s, '%Y%m%d:%H%M').replace(tzinfo=local.tzinfo) for s in (left, right))
            if start <= local < end:
                return True
    except (ValueError, KeyError, AttributeError):
        pass
    return False


def positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and 0 < value < 1e8


@dataclass
class TickBook:
    mode: int | None = None
    blocked: bool = False
    ticks: dict[int, tuple[float, datetime]] = field(default_factory=dict)
    first_quote: datetime | None = None
    quote_refreshed: bool = False
    error: str = ''

    def set_mode(self, mode: int) -> None:
        if mode != 1:
            self.blocked = True  # never accept a mixed-mode request
        self.mode = mode

    def put(self, kind: int, value: float, at: datetime) -> None:
        if kind in DELAYED_PRICE_TYPES or kind in DELAYED_COMPUTATION_TYPES:
            self.blocked = True
            return
        if kind not in (LIVE_BID, LIVE_ASK, LIVE_MODEL_IV):
            return  # never use last, close, or a different IV method
        if not positive(value) or (kind == LIVE_MODEL_IV and value > 10):
            self.ticks.pop(kind, None)
            return
        self.ticks[kind] = (value, at)
        if kind in (LIVE_BID, LIVE_ASK) and LIVE_BID in self.ticks and LIVE_ASK in self.ticks:
            if self.first_quote is None:
                self.first_quote = at
            elif (at - self.first_quote).total_seconds() >= 0.5:
                self.quote_refreshed = True

    def values(self, option: bool) -> tuple[float, float, datetime, float | None, datetime | None] | None:
        if self.mode != 1 or self.blocked or self.error or not self.quote_refreshed:
            return None
        try:
            bid, bt = self.ticks[LIVE_BID]
            ask, at = self.ticks[LIVE_ASK]
            iv, it = self.ticks[LIVE_MODEL_IV] if option else (None, None)
        except KeyError:
            return None
        if bid > ask:
            return None
        return bid, ask, min(bt, at), iv, it


class QuoteCallbacks:
    """Process only contract metadata, market data and request errors."""

    def __init__(self) -> None:
        self.metadata: dict[int, tuple[list, asyncio.Event]] = {}
        self.books: dict[int, TickBook] = {}
        self.errors: dict[int, str] = {}
        self.halt = ''

    @staticmethod
    def ignore(*_args: Any) -> None:
        return None

    def __getattr__(self, key: str) -> Any:
        # Decoder uses these optional packet hooks. Do not create arbitrary data handlers.
        if key in ('tcpDataArrived', 'tcpDataProcessed') or key.startswith('_'):
            raise AttributeError(key)
        return self.ignore  # discard unsolicited protocol messages without using their contents

    def setEventsDone(self) -> None:
        for _, event in self.metadata.values():
            event.set()

    def connectionClosed(self) -> None:
        self.halt = 'IBKR disconnected during the capture. No reconnect attempted.'
        self.setEventsDone()

    def error(self, req_id: int, code: int, _text: str, *_args: Any) -> None:
        if code in INFO_CODES:
            return
        if code in BLOCKING_ERRORS:
            self.halt = f'IBKR stopped the capture (API code {code}); check connection, allocated client ID and spare quote lines.'
            self.setEventsDone()
        elif req_id in self.metadata:
            self.errors[req_id] = f'IBKR contract or chain request failed (API code {code}).'
            self.metadata[req_id][1].set()
        elif req_id in self.books:
            self.books[req_id].error = f'IBKR quote request failed (API code {code}); check the applicable entitlements.'

    def _add(self, req_id: int, item: Any) -> None:
        if req_id in self.metadata:
            rows = self.metadata[req_id][0]
            if len(rows) < 100:
                rows.append(item)
            else:
                self.errors[req_id] = 'IBKR returned too many contract matches; the request is ambiguous.'

    def _end(self, req_id: int) -> None:
        if req_id in self.metadata:
            self.metadata[req_id][1].set()

    def contractDetails(self, req_id: int, details: Any) -> None:
        self._add(req_id, details)

    contractDetailsEnd = _end

    def securityDefinitionOptionParameter(self, req_id: int, exchange: str, underlying: int,
                                          trading_class: str, multiplier: str, expiries: list[str], strikes: list[float]) -> None:
        if exchange == 'SMART':
            self._add(req_id, (underlying, trading_class, multiplier, expiries, strikes))

    securityDefinitionOptionParameterEnd = _end

    def marketDataType(self, req_id: int, mode: int) -> None:
        if req_id in self.books:
            self.books[req_id].set_mode(mode)

    def priceSizeTick(self, req_id: int, kind: int, price: float, _size: float) -> None:
        if req_id in self.books:
            self.books[req_id].put(kind, price, utcnow())

    def tickOptionComputation(self, req_id: int, kind: int, _attr: int, iv: float, *_args: Any) -> None:
        if req_id in self.books and kind in {LIVE_MODEL_IV, *DELAYED_COMPUTATION_TYPES}:
            self.books[req_id].put(kind, iv, utcnow())


def pairs(expiries: list[str], trade_date: date, settings: Settings) -> list[tuple[str, str]]:
    dated = {}
    for raw in expiries:
        try:
            dt = datetime.strptime(raw, '%Y%m%d').date()
        except (TypeError, ValueError):
            continue
        if dt > trade_date:
            dated[raw] = (dt - trade_date).days
    fronts = [d for d, days in dated.items() if abs(days - settings.front) <= settings.tolerance]
    backs = [d for d, days in dated.items() if abs(days - settings.back) <= settings.tolerance]
    return sorted(((a, b) for a in fronts for b in backs if a < b), key=lambda pair: (
        abs(dated[pair[0]] - settings.front) + abs(dated[pair[1]] - settings.back), *pair))[:MAX_PAIR_CHOICES]


class Collector:
    def __init__(self, client: Any, callbacks: QuoteCallbacks, stock: Any, option: Any) -> None:
        self.client, self.cb, self.stock, self.option = client, callbacks, stock, option

    def check(self) -> None:
        if self.cb.halt:
            raise StopBatch(self.cb.halt)

    async def metadata(self, action: Any, *args: Any) -> list:
        self.check()
        req = self.client.getReqId()
        entries: list[Any] = []
        event = asyncio.Event()
        self.cb.metadata[req] = entries, event
        try:
            action(req, *args)
            await asyncio.wait_for(event.wait(), 5)
            self.check()
            if req in self.cb.errors:
                raise CaptureError(self.cb.errors[req])
            return entries
        except asyncio.TimeoutError as exc:
            raise StopBatch('IBKR did not answer a contract lookup in time. Stopped rather than retrying.') from exc
        finally:
            self.cb.metadata.pop(req, None)
            self.cb.errors.pop(req, None)

    def subscribe(self, contract: Any) -> int:
        self.check()
        req = self.client.getReqId()
        self.cb.books[req] = TickBook()
        try:
            self.client.reqMktData(req, contract, '', False, False, [])
        except BaseException:
            self.cb.books.pop(req, None)
            raise
        return req

    def cancel(self, ids: list[int]) -> None:
        for req in ids:
            self.cb.books.pop(req, None)
            if self.client.isReady():
                self.client.cancelMktData(req)

    async def wait_quotes(self, ids: list[int], settings: Settings, option_quotes: bool, seconds: float) -> tuple[datetime, list]:
        loop = asyncio.get_running_loop()
        stop = loop.time() + seconds
        while loop.time() < stop:
            self.check()
            books = [self.cb.books[i] for i in ids]
            if any(b.blocked for b in books):
                raise CaptureError('IBKR supplied delayed/frozen or mixed data. Skipped; Live only.')
            if error := next((b.error for b in books if b.error), ''):
                raise CaptureError(error)
            now = utcnow()
            vals = [b.values(option_quotes and i > 0) for i, b in enumerate(books)]
            if all(v is not None for v in vals):
                obs = [t for v in vals for t in (v[2], v[4]) if t is not None]
                if (max(obs) <= now and (now - min(obs)).total_seconds() <= settings.max_age
                        and (max(obs) - min(obs)).total_seconds() <= settings.max_skew):
                    return now, vals
            await asyncio.sleep(0.10)
        if any(b.mode is None for b in books):
            raise CaptureError('No explicit live market-data confirmation from IBKR. Check options and underlying entitlements.')
        raise CaptureError('No synchronized fresh bids, asks and model IV. Quiet/illiquid or incomplete feeds are skipped.')

    async def for_symbol(self, symbol: str, settings: Settings) -> dict[str, Any]:
        now = utcnow()
        trade_date = now.astimezone(NY).date()
        require_regular_session(now)
        stocks = await self.metadata(self.client.reqContractDetails, self.stock(symbol, 'SMART', 'USD'))
        stocks = [c for c in stocks if c.contract.symbol == symbol and c.contract.currency == 'USD'
                  and c.contract.secType == 'STK' and c.contract.conId > 0]
        if len(stocks) != 1:
            raise CaptureError('Underlying contract missing or ambiguous (standard USD US equities only).')
        stock = stocks[0]
        if not in_liquid_hours(stock, utcnow()):
            raise CaptureError('IBKR did not confirm an open liquid session for the underlying.')
        active: list[int] = []
        try:
            active.append(self.subscribe(stock.contract))
            _, spot_vals = await self.wait_quotes(active, settings, False, 12)
            spot = (spot_vals[0][0] + spot_vals[0][1]) / 2
            chains = await self.metadata(self.client.reqSecDefOptParams, symbol, '', 'STK', stock.contract.conId)
            chains = [c for c in chains if c[0] == stock.contract.conId and c[1] == symbol and c[2] == '100']
            if len(chains) != 1:
                raise CaptureError('Could not confirm one standard SMART options series; adjusted contracts are not used.')
            _, trading_class, multiplier, expiries, all_strikes = chains[0]
            strikes = sorted({x for x in all_strikes if positive(x)}, key=lambda s: (abs(s-spot), s))[:MAX_STRIKES]
            rights = ('C', 'P') if settings.right == 'both' else (settings.right,)
            cache: dict[tuple[str, float, str], Any] = {}

            async def qualify(expiry: str, strike: float, right: str) -> Any:
                key = (expiry, strike, right)
                if key not in cache:
                    q = self.option(symbol, expiry, strike, right, 'SMART', multiplier, 'USD', tradingClass=trading_class)
                    try:
                        rows = await self.metadata(self.client.reqContractDetails, q)
                    except StopBatch:
                        raise
                    except CaptureError:
                        rows = []
                    rows = [x for x in rows if x.contract.conId > 0 and x.underConId == stock.contract.conId
                            and x.contract.symbol == symbol and x.contract.currency == 'USD'
                            and x.contract.secType == 'OPT' and x.contract.tradingClass == trading_class
                            and x.contract.multiplier == multiplier and x.contract.right == right
                            and x.contract.strike == strike and x.contract.lastTradeDateOrContractMonth == expiry
                            and in_liquid_hours(x, utcnow())]
                    cache[key] = rows[0].contract if len(rows) == 1 else None
                return cache[key]

            qualified = None
            for f, b in pairs(expiries, trade_date, settings):
                for strike in strikes:
                    contracts = await asyncio.gather(*(qualify(d, strike, right) for right in rights for d in (f, b)))
                    if all(contracts):
                        qualified = contracts
                        break
                if qualified:
                    break
            if not qualified:
                raise CaptureError('No qualified standard same-strike expiry pair in the limited near-spot search.')
            for contract in qualified:
                active.append(self.subscribe(contract))
            captured, values = await self.wait_quotes(active, settings, True, 22)
            require_regular_session(captured)
            bid, ask, spot_at, *_ = values[0]
            spot = (bid + ask) / 2
            series = f'{trading_class}_USD_{multiplier}_STANDARD'
            ticks = []
            for contract, (bid, ask, quote_at, iv, iv_at) in zip(qualified, values[1:]):
                ticks.append(dict(series=series, right=contract.right,
                    expiry=datetime.strptime(contract.lastTradeDateOrContractMonth, '%Y%m%d').date().isoformat(),
                    strike=format(Decimal(str(contract.strike)).normalize(), 'f'), bid=bid, ask=ask, iv=iv,
                    iv_basis='IBKR model IV', state='live', quote_at=quote_at.isoformat(), iv_at=iv_at.isoformat()))
            return dict(symbol=symbol, series=series, trade_date=trade_date.isoformat(),
                        captured_at=captured.isoformat(), spot=spot, spot_at=spot_at.isoformat(),
                        spot_state='live', options=ticks)
        finally:
            self.cancel(active)

    async def batch(self, symbols: list[str], settings: Settings) -> dict[str, Any]:
        captured = []
        skipped = []
        started = asyncio.get_running_loop().time()
        self.client.reqMarketDataType(1)
        for i, symbol in enumerate(symbols):
            try:
                remaining = BATCH_SECONDS - (asyncio.get_running_loop().time() - started)
                if remaining <= 0:
                    raise asyncio.TimeoutError
                captured.append(await asyncio.wait_for(self.for_symbol(symbol, settings), min(55, remaining)))
            except (asyncio.TimeoutError, StopBatch) as exc:
                msg = str(exc) if isinstance(exc, StopBatch) else 'Capture time limit reached; no retries attempted.'
                skipped += [dict(symbol=s, reason=msg) for s in symbols[i:]]
                break
            except CaptureError as exc:
                skipped.append(dict(symbol=symbol, reason=str(exc)))
        return dict(schema_version=1, source_kind='recorded', as_of=utcnow().isoformat(),
                    capture_origin='ibkr', watchlist=captured, capture_skips=skipped)


async def _live(symbols: list[str], port: int, client_id: int, settings: Settings) -> dict[str, Any]:
    try:
        from ib_async import Client, Option, Stock
    except ImportError as exc:
        raise CaptureError('Install the dashboard IBKR requirements before connecting.') from exc
    callbacks = QuoteCallbacks()
    client = Client(callbacks)  # NOT IB.connect(): only protocol handshake, no account requests
    client.MaxRequests = 20
    try:
        await client.connectAsync(HOST, port, client_id, timeout=6)
        return await Collector(client, callbacks, Stock, Option).batch(symbols, settings)
    except (OSError, asyncio.TimeoutError) as exc:
        raise CaptureError('Could not connect to the selected local IBKR API port. Check the already-running session, port and unused client ID. No retry attempted.') from exc
    finally:
        client.disconnect()


def capture(raw_tickers: str, port: int, client_id: int, settings: Settings) -> dict[str, Any]:
    if not 1024 <= port <= 65535 or not 1 <= client_id <= 2_147_483_647:
        raise CaptureError('Enter the actual loopback API port and an allocated nonzero, non-master client ID.')
    if settings.max_age > 90 or settings.max_skew > 15 or settings.allow_nonlive:
        raise CaptureError('Live mode requires at most 90 seconds quote age and 15 seconds skew, with non-live data disabled.')
    symbols = watchlist(raw_tickers)
    require_regular_session(utcnow())
    if not _CAPTURE.acquire(blocking=False):
        raise CaptureError('A capture is already running in this dashboard process.')
    try:
        return asyncio.run(_live(symbols, port, client_id, settings))
    finally:
        _CAPTURE.release()
