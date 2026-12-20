import copy
from datetime import date
import unittest

from calendar_iv_context import ContextError, check_context, relative_to_expiries
from calendar_iv_scanner import Settings, scan
from make_calendar_iv_demo import equity_demo


class Memory:
    def __init__(self, document):
        self.document = document

    def read(self):
        return self.document


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.doc = equity_demo()
        self.raw = self.doc['ticker_context']
        self.pair = scan(Memory(self.doc), Settings(right='C'))[0]

    def test_examples_synthetic_quotes_real_ticker_labels(self):
        rows = scan(Memory(self.doc), Settings())
        self.assertEqual({row['symbol'] for row in rows}, {'AAPL', 'MSFT'})
        self.assertTrue(all(row['front_state'] == 'synthetic' for row in rows))
        self.assertTrue(all(row['event_status'] == 'unknown' and row['iv_rank'] is None for row in rows))

    def test_estimates_remain_unconfirmed_and_between(self):
        context = check_context(self.raw)
        for ticker, expected in [('AAPL', date(2027, 1, 28)), ('MSFT', date(2027, 1, 27))]:
            item = context['tickers'][ticker]['earnings'][0]
            self.assertEqual((item['date'], item['status']), (expected, 'estimate'))
            self.assertEqual(relative_to_expiries(expected, self.pair), 'Between the matched expiries')

    def test_expiry_boundary_not_between(self):
        self.assertTrue(relative_to_expiries(date(2027, 1, 8), self.pair).startswith('On an expiry date'))
        self.assertTrue(relative_to_expiries(date(2027, 2, 5), self.pair).startswith('On an expiry date'))
        self.assertEqual(relative_to_expiries(date(2027, 2, 6), self.pair), 'After both expiries')
        self.assertEqual(relative_to_expiries(date(2027, 1, 7), self.pair), 'Before both expiries')
        self.assertEqual(relative_to_expiries(date(2027, 1, 7), None), 'No matched pair to compare')

    def test_invalid_status_dates_and_links_refused(self):
        for key, value in [('status', 'rumor'), ('date', '2027-02-30'), ('url', 'javascript:alert(1)'),
                           ('url', 'https://example.test@other.test/'), ('session', 'UTC noon')]:
            with self.subTest(key=key, value=value):
                raw = copy.deepcopy(self.raw)
                raw['tickers']['MSFT']['earnings'][0][key] = value
                with self.assertRaises(ContextError):
                    check_context(raw)

    def test_future_news_date_refused(self):
        self.raw['tickers']['AAPL']['news'][0]['date'] = '2026-12-21'
        with self.assertRaises(ContextError):
            check_context(self.raw)

    def test_context_does_not_change_scanner_output(self):
        old = scan(Memory(self.doc), Settings())
        self.doc.pop('ticker_context')
        self.assertIsNone(check_context(None))
        self.assertEqual(old, scan(Memory(self.doc), Settings()))


if __name__ == '__main__':
    unittest.main()
