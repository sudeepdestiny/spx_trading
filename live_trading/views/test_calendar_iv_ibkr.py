import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from calendar_iv_ibkr import (CaptureError, Collector, HOST, QuoteCallbacks, TickBook,
                              capture, in_liquid_hours, require_regular_session, watchlist)
from calendar_iv_scanner import Settings, scan

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)


class Memory:
    def __init__(self, doc):
        self.doc = doc

    def read(self):
        return self.doc


def stock(symbol, exchange, currency):
    return SimpleNamespace(symbol=symbol, exchange=exchange, currency=currency, secType='STK', conId=1)


def option(symbol, expiry, strike, right, exchange, multiplier, currency, **kw):
    return SimpleNamespace(symbol=symbol, lastTradeDateOrContractMonth=expiry, strike=strike, right=right,
                           exchange=exchange, multiplier=multiplier, currency=currency, secType='OPT', conId=2, **kw)


class MockClient:
    """An offline quote/metadata surface: no connection or account/order functions."""
    def __init__(self, cb):
        self.cb = cb
        self.serial = 1
        self.calls = []
        self.active = set()
        self.peak = 0
        self.modes = {}
        self.lockout = None

    def getReqId(self):
        self.serial += 1
        return self.serial

    def isReady(self):
        return True

    def reqMarketDataType(self, mode):
        self.calls.append(('mode', mode))

    def reqContractDetails(self, req, contract):
        self.calls.append(('qualify', contract.symbol, contract.secType))
        detail = SimpleNamespace(contract=contract, underConId=1, timeZoneId='US/Eastern',
                                 liquidHours='20261221:0930-20261221:1600')
        self.cb.contractDetails(req, detail)
        self.cb.contractDetailsEnd(req)

    def reqSecDefOptParams(self, req, symbol, _unused, kind, conid):
        self.calls.append(('chain', symbol, kind, conid))
        self.cb.securityDefinitionOptionParameter(req, 'SMART', conid, symbol, '100',
                                                  ['20270208', '20270111'], [95, 100, 105])
        self.cb.securityDefinitionOptionParameterEnd(req)

    def reqMktData(self, req, contract, generic, snapshot, regulatory, options):
        self.calls.append(('subscribe', contract.symbol, generic, snapshot, regulatory, options))
        self.active.add(req)
        self.peak = max(self.peak, len(self.active))
        if self.lockout == contract.symbol:
            self.cb.error(req, 101, 'limit')
            return
        mode = self.modes.get(contract.symbol, 1)
        if mode is not None:
            self.cb.marketDataType(req, mode)
        book = self.cb.books[req]
        bid, ask = (100, 100.1) if contract.secType == 'STK' else (1, 1.25)
        book.put(1, bid, NOW - timedelta(seconds=1))
        book.put(2, ask, NOW - timedelta(seconds=1))
        self.cb.priceSizeTick(req, 1, bid, 2)
        if contract.secType == 'OPT':
            self.cb.tickOptionComputation(req, 13, 0, .25 if contract.lastTradeDateOrContractMonth < '20270201' else .20)

    def cancelMktData(self, req):
        self.calls.append(('cancel', req))
        self.active.remove(req)


class Validation(unittest.TestCase):
    def test_watchlist_and_preflight(self):
        self.assertEqual(watchlist('aapl, msft\nAAPL'), ['AAPL', 'MSFT'])
        self.assertEqual(HOST, '127.0.0.1')
        with self.assertRaises(CaptureError):
            watchlist('AAPL;MSFT')
        with self.assertRaises(CaptureError):
            capture('AAPL', 4001, 0, Settings())
        with self.assertRaises(CaptureError):
            capture('AAPL', 4001, 53, Settings(max_age=91))
        with self.assertRaises(CaptureError):
            require_regular_session(NOW - timedelta(days=1))
        require_regular_session(NOW)
        self.assertFalse(in_liquid_hours(SimpleNamespace(liquidHours='20261221:CLOSED', timeZoneId='US/Eastern'), NOW))
        self.assertTrue(in_liquid_hours(SimpleNamespace(liquidHours='20261221:0930-1600', timeZoneId='US/Eastern'), NOW))

    def test_refuse_initial_unknown_delayed_or_invalid_ticks(self):
        book = TickBook()
        before = NOW - timedelta(seconds=1)
        book.put(1, 1, before)
        book.put(2, 1.4, before)
        book.put(13, .2, before)
        book.set_mode(1)
        self.assertIsNone(book.values(True))  # initial packet only
        book.put(1, 1, NOW)
        self.assertEqual(book.values(True)[2:], (before, .2, before))
        book.put(13, -1, NOW)
        self.assertIsNone(book.values(True))
        book.put(13, .2, NOW)
        book.put(83, .2, NOW)
        self.assertIsNone(book.values(True))  # delayed packet cannot be laundered by an earlier live mode
        book.set_mode(1)
        self.assertIsNone(book.values(True))

    def test_per_symbol_as_of_for_sequential_captures(self):
        from make_calendar_iv_demo import demo
        doc = demo()
        for entry in doc['watchlist']:
            entry['captured_at'] = doc['as_of']
        doc['as_of'] = '2026-12-18T15:15:05Z'
        self.assertEqual(sum(r['status'] == 'compared' for r in scan(Memory(doc), Settings())), 5)

    def test_low_level_decoder_dispatches_only_expected_values(self):
        from ib_async.client import Client
        cb = QuoteCallbacks()
        cb.books[42] = TickBook()
        client = Client(cb)  # never calls connect or touches a socket
        client.decoder.handlers[58](['58', '1', '42', '1'])
        client.decoder.handlers[1](['1', '6', '42', '1', '5.0', '10', '0'])
        client.decoder.handlers[21](['21', '42', '13', '0', '0.24', '0', '0', '0', '0', '0', '0', '100'])
        self.assertEqual(cb.books[42].mode, 1)
        self.assertEqual(cb.books[42].ticks[1][0], 5)
        self.assertEqual(cb.books[42].ticks[13][0], .24)


class CaptureFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cb = QuoteCallbacks()
        self.client = MockClient(self.cb)
        self.collector = Collector(self.client, self.cb, stock, option)

    async def test_two_equities_only_five_quote_lines_never_regulatory(self):
        with patch('calendar_iv_ibkr.utcnow', return_value=NOW):
            doc = await self.collector.batch(['AAPL', 'MSFT'], Settings())
        self.assertEqual(len(doc['watchlist']), 2)
        self.assertFalse(doc['capture_skips'])
        self.assertFalse(self.client.active)
        self.assertEqual(self.client.peak, 5)
        self.assertEqual({req[3:5] for req in self.client.calls if req[0] == 'subscribe'}, {(False, False)})
        self.assertEqual([r['front_minus_back_iv_pp'] for r in scan(Memory(doc), Settings())], [5] * 4)
        self.assertEqual({a[0] for a in self.client.calls}, {'mode', 'qualify', 'chain', 'subscribe', 'cancel'})

    async def test_delayed_symbol_skipped_without_downgrading(self):
        self.client.modes['AAPL'] = 3
        with patch('calendar_iv_ibkr.utcnow', return_value=NOW):
            doc = await self.collector.batch(['AAPL', 'MSFT'], Settings())
        self.assertEqual([r['symbol'] for r in doc['watchlist']], ['MSFT'])
        self.assertIn('delayed', doc['capture_skips'][0]['reason'])
        self.assertEqual([a for a in self.client.calls if a[0] == 'mode'], [('mode', 1)])
        self.assertFalse(self.client.active)

    async def test_line_limit_stops_entire_capture(self):
        self.client.lockout = 'AAPL'
        with patch('calendar_iv_ibkr.utcnow', return_value=NOW):
            doc = await self.collector.batch(['AAPL', 'MSFT'], Settings())
        self.assertFalse(doc['watchlist'])
        self.assertEqual(len(doc['capture_skips']), 2)
        self.assertIn('101', doc['capture_skips'][0]['reason'])
        self.assertNotIn('MSFT', str(self.client.calls))
        self.assertFalse(self.client.active)


if __name__ == '__main__':
    unittest.main()
