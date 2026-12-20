import copy
import unittest

from make_calendar_iv_demo import demo
from calendar_iv_scanner import Settings, csv_value, scan


class Memory:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.d = demo()

    def scan(self, **kw):
        return scan(Memory(self.d), Settings(**kw))

    def q(self, day, strike='100', right='C'):
        return next(q for q in self.d['watchlist'][0]['options']
                    if (q['expiry'], q['strike'], q['right']) == (day, strike, right))

    def test_comparisons_and_units(self):
        a, b, c = self.scan(right='C')
        self.assertEqual((a['status'], a['term_structure'], a['front_minus_back_iv_pp']),
                         ('compared', 'backwardation', 4))
        self.assertEqual((b['term_structure'], b['front_minus_back_iv_pp']), ('contango', -4))
        self.assertEqual(c['term_structure'], 'flat')
        self.assertEqual(a['long_calendar_crossing_cost_points'], 1.6)
        self.assertEqual(a['front_iv_pct'], 25)
        self.assertEqual(a['back_iv_pct'], 21)
        self.assertEqual((a['front_dte'], a['back_dte'], a['strike'], a['right']), (21, 49, '100', 'C'))

    def test_IV_rank_comparable_and_missing(self):
        a, _, c = self.scan(right='C')
        self.assertEqual((a['iv_rank'], a['rank_observations'], a['rank_status']), (50, 252, 'ok'))
        self.assertIsNone(c['iv_rank'])
        self.assertEqual(c['rank_status'], 'benchmark missing')

    def test_rank_ignores_wrong_basis_and_future(self):
        history = self.d['watchlist'][0]['rank_index']['history']
        history[:] = [{**v, 'basis': 'different'} for v in history]
        history.append(dict(date='2027-02-20', iv=.25, basis='DEMO fixed-tenor benchmark/method v1'))
        a = self.scan(right='C')[0]
        self.assertEqual((a['rank_observations'], a['rank_status']), (0, 'insufficient comparable history'))
        self.assertEqual(a['status'], 'compared')

    def test_flat_rank_and_duplicate_history(self):
        history = self.d['watchlist'][0]['rank_index']['history']
        for bar in history:
            bar['iv'] = .20
        self.assertEqual(self.scan(right='C')[0]['rank_status'], 'historical range is flat')
        history.append(dict(history[1], iv=.21))
        self.assertIn('conflicting', self.scan(right='C')[0]['rank_status'])

    def test_rank_stale_current_and_history(self):
        index = self.d['watchlist'][0]['rank_index']
        index['history'] = index['history'][10:]
        self.assertEqual(self.scan(right='C')[0]['rank_status'], 'historical benchmark is stale')
        index['current']['date'] = '2026-12-04'
        self.assertIn('stale', self.scan(right='C')[0]['rank_status'])

    def test_historical_range_includes_latest(self):
        self.d['watchlist'][0]['rank_index']['current']['iv'] = .27
        self.assertEqual(self.scan(right='C')[0]['iv_rank'], 100)

    def test_same_right_and_series_do_not_mix(self):
        for q in self.d['watchlist'][0]['options']:
            if q['right'] == 'C' and q['expiry'] == '2027-02-05':
                q['series'] = 'DIFFERENT_SETTLEMENT'
        a, ap, *_ = self.scan()
        self.assertEqual(a['status'], 'skipped')
        self.assertEqual((ap['status'], ap['right']), ('compared', 'P'))

    def test_select_closest_common_strike_even_if_unlisted_on_one_leg(self):
        e = self.d['watchlist'][0]
        e['options'].remove(self.q('2027-02-05'))
        self.assertEqual(self.scan(right='C')[0]['strike'], '105')

    def test_duplicate_is_rejected_not_arbitrarily_selected(self):
        self.d['watchlist'][0]['options'].append(copy.deepcopy(self.q('2027-02-05')))
        with self.assertRaisesRegex(ValueError, 'duplicate quote'):
            self.scan()

    def test_stale_quote_no_strike_fallback(self):
        row = self.scan(right='P')[-1]
        self.assertEqual((row['status'], row['strike']), ('skipped', '100'))
        self.assertIn('stale', row['reason'])

    def test_future_and_uncoupled_observations(self):
        q = self.q('2027-02-05')
        q['iv_at'] = '2026-12-18T15:10:06Z'
        self.assertIn('future', self.scan(right='C')[0]['reason'])
        q['iv_at'] = '2026-12-18T15:09:01Z'
        self.assertIn('too far apart', self.scan(right='C')[0]['reason'])

    def test_missing_iv_crossed_market_and_mixed_bases(self):
        b = self.q('2027-02-05')
        b['iv'] = -1
        self.assertIn('invalid IV', self.scan(right='C')[0]['reason'])
        b['iv'] = .22
        b['bid'] = 20
        self.assertIn('crossed', self.scan(right='C')[0]['reason'])
        b['bid'] = 4
        b['iv_basis'] = 'different'
        self.assertIn('bases differ', self.scan(right='C')[0]['reason'])

    def test_nonlive_requires_opt_in_and_is_never_mixed(self):
        self.d['source_kind'] = 'recorded'
        for e in self.d['watchlist']:
            e['spot_state'] = 'delayed'
            for q in e['options']:
                q['state'] = 'delayed'
        self.assertIn('disallowed', self.scan(right='C')[0]['reason'])
        self.assertEqual(self.scan(right='C', allow_nonlive=True)[0]['front_state'], 'delayed')
        self.q('2027-02-05')['state'] = 'live'
        self.assertIn('states differ', self.scan(right='C', allow_nonlive=True)[0]['reason'])

    def test_absent_spot_or_spot_timestamp_skips(self):
        e = self.d['watchlist'][0]
        del e['spot_at']
        self.assertIn('spot timestamp', self.scan(right='C')[0]['reason'])
        e['spot_at'] = '2026-12-18T15:00:00Z'
        self.assertIn('stale', self.scan(right='C')[0]['reason'])

    def test_event_coverage_and_boundaries(self):
        self.d['watchlist'][0]['events'] += [dict(date='2027-01-08', name='Boundary'),
                                                dict(date='2027-02-06', name='Outside')]
        a, b, c = self.scan(right='C')
        self.assertEqual((a['event_status'], b['event_status'], c['event_status']),
                         ('listed', 'none listed', 'unknown'))
        self.assertEqual([event['boundary'] for event in a['events']], [True, False])
        del self.d['watchlist'][0]['event_coverage']
        self.assertEqual(self.scan(right='C')[0]['event_status'], 'listed; coverage incomplete')

    def test_dte_band_and_flat_tolerance(self):
        self.assertEqual(self.scan(right='C', front=5, tolerance=1)[0]['status'], 'skipped')
        self.q('2027-02-05')['iv'] = .249
        self.assertEqual(self.scan(right='C')[0]['term_structure'], 'flat')

    def test_csv_exports_text_without_formula_injection(self):
        self.assertEqual(csv_value('  =1+1'), "'  =1+1")
        self.assertEqual(csv_value('\tDEMO'), "'\tDEMO")
        self.assertEqual(csv_value(-4.0), -4.0)

    def test_invalid_settings_and_missing_utc_offset(self):
        with self.assertRaises(ValueError):
            self.scan(front=70)
        self.d['as_of'] = '2026-12-18T15:10:00'
        with self.assertRaisesRegex(ValueError, 'UTC offset'):
            self.scan()


if __name__ == '__main__':
    unittest.main()
