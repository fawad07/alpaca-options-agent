"""A failed price download must be reported, never shown as a quiet market.
Fake broker and fake prices only: no network, no trades, no Discord."""
import asyncio, contextlib, io, os, sys, unittest
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pandas as pd, requests
from test_tax_ledger import Base
from test_leftover_coins import ACCT, COINS, Market
import agent, data

QUIET = 'no signal — nothing actionable across options + crypto'


def bars(n=300, step=0.0):
    """Flat prices give no buy signal; step > 0 is an uptrend with pullbacks (a buy signal)."""
    c = [100 + step * i + (3 if i % 2 else -3) for i in range(n)]
    return pd.DataFrame({'open': c, 'high': c, 'low': c, 'close': c, 'volume': 1},
                        index=pd.date_range('2026-01-01', periods=n))


FALLING, RISING, NONE = bars(step=-0.1), bars(step=0.3), pd.DataFrame()


class PriceData(Base):
    def go(self, prices):
        """prices: {coin: bars}; every other coin is in a downtrend (spot can't act on it)."""
        @contextlib.asynccontextmanager
        async def session(acct=None):
            yield Market(positions=[])
        out = io.StringIO()
        with mock.patch('mcp_client.mcp_session', session), mock.patch('notify.send'), \
                mock.patch('config.REGIME_ENABLE', False), \
                mock.patch('data.fetch_bars', side_effect=lambda s, *a: prices.get(s, FALLING)), \
                contextlib.redirect_stdout(out):
            r = asyncio.run(agent.run_live(ACCT))
        return r, out.getvalue()

    def test_all_prices_loaded_journal_line_is_unchanged(self):
        r, out = self.go({})
        self.assertEqual(r['summary'], QUIET)
        self.assertNotIn('price data', out)

    def test_failed_coin_is_named_in_journal_and_log(self):
        r, out = self.go({'PAXG/USD': NONE})
        self.assertEqual(r['summary'], QUIET + '; ⚠️ no usable price data: PAXG/USD')
        self.assertIn('no usable price data: PAXG/USD', out)

    def test_too_few_days_of_prices_is_reported_too(self):
        r, _ = self.go({'LINK/USD': bars(10)})
        self.assertIn('no usable price data: LINK/USD', r['summary'])

    def test_all_failed_does_not_claim_no_signal(self):
        r, _ = self.go({c: NONE for c in COINS})
        self.assertNotIn('no signal', r['summary'])
        self.assertIn('no usable price data: ' + ', '.join(COINS), r['summary'])

    def test_failure_does_not_stop_another_coin_from_trading(self):
        r, _ = self.go({'PAXG/USD': NONE, 'BTC/USD': RISING})
        self.assertEqual(r['new_trades'], 1)
        self.assertIn('BOUGHT', r['summary'])
        self.assertIn('no usable price data: PAXG/USD', r['summary'])

    def test_dry_run_reports_it_separately(self):
        out = io.StringIO()
        with mock.patch('accounts.current_account', return_value=ACCT), contextlib.redirect_stdout(out), \
                mock.patch('data.fetch_bars', side_effect=lambda s, *a: NONE if s == 'PAXG/USD' else FALLING):
            agent.run_dry()
        self.assertIn('no usable price data: PAXG/USD', out.getvalue())
        self.assertIn('(3 not actionable: BTC/USD, ETH/USD, LINK/USD)', out.getvalue())

    def test_download_failure_says_why(self):
        for fake, why in (({'return_value': NS(status_code=429)}, 'HTTP 429'),
                          ({'side_effect': requests.Timeout('x')}, 'Timeout')):
            out = io.StringIO()
            with self.subTest(why), mock.patch('requests.get', **fake), contextlib.redirect_stdout(out):
                self.assertTrue(data.fetch_bars('PAXG/USD', 'crypto').empty)
                self.assertIn(f'PAXG-USD: price download failed ({why})', out.getvalue())



TODAY = pd.Timestamp.now(tz='UTC').tz_localize(None).normalize()


def ago(n):
    return TODAY - pd.Timedelta(days=n)


def yahoo(*missing):
    """Ten days of Yahoo prices ending today, with some days blank (as Yahoo really sends them)."""
    days = [ago(n) for n in range(9, -1, -1)]
    c = [None if d in [ago(m) for m in missing] else 100.0 for d in days]
    q = {k: c for k in ('open', 'high', 'low', 'close', 'volume')}
    return NS(status_code=200, json=lambda: {'chart': {'result': [{'timestamp': [int(d.timestamp()) for d in days], 'indicators': {'quote': [q]}}]}})


def alpaca(n=1, status=200, pair='PAXG/USD', close=105.0):
    bar = {'t': f'{ago(n):%Y-%m-%d}T00:00:00Z', 'o': 101, 'h': 106, 'l': 99, 'c': close, 'v': 2}
    return NS(status_code=status, json=lambda: {'bars': {pair: [bar]}})


class MissingDay(unittest.TestCase):
    """Yahoo leaves yesterday blank for a while after midnight UTC. Only that day comes from Alpaca."""
    def fetch(self, *replies, symbol='PAXG/USD', kind='crypto'):
        out = io.StringIO()
        with mock.patch('requests.get', side_effect=list(replies)) as get, mock.patch('data.time.sleep'), contextlib.redirect_stdout(out):
            df = data.fetch_bars(symbol, kind)
        self.urls, self.out = [c.args[0].split('/')[2] for c in get.call_args_list], out.getvalue()
        return df

    def test_yesterday_is_filled_and_nothing_else_changes(self):
        df, full = self.fetch(yahoo(1), alpaca()), self.fetch(yahoo())
        self.assertEqual((len(df), list(df.columns)), (10, list(full.columns)))
        self.assertEqual(df.loc[ago(1)].tolist(), [101, 106, 99, 105, 2])
        self.assertTrue(df.index.is_monotonic_increasing)
        pd.testing.assert_frame_equal(df.drop(ago(1)), full.drop(ago(1)), check_freq=False)
        import strategies
        self.assertEqual(strategies.completed(df).index[-1], ago(1))

    def test_alpaca_is_not_asked_when_yahoo_is_complete(self):
        self.fetch(yahoo()); self.assertEqual(self.urls, ['query1.finance.yahoo.com'])

    def test_stocks_never_use_alpaca(self):
        self.fetch(yahoo(1), symbol='SPY', kind='stock'); self.assertEqual(self.urls, ['query1.finance.yahoo.com'])

    def test_a_brief_failure_is_retried(self):
        for first in (alpaca(status=429), requests.ConnectionError('x')):
            self.assertEqual(len(self.fetch(yahoo(1), first, alpaca())), 10)

    def test_if_alpaca_fails_the_day_stays_missing_and_the_run_says_so(self):
        import strategies
        for bad in (alpaca(status=500), requests.Timeout('x'), alpaca(n=2), alpaca(pair='BTC/USD'), alpaca(close=None)):
            df = self.fetch(yahoo(1), bad, bad)
            self.assertEqual(len(df), 9); self.assertIn('could not be filled', self.out)
            self.assertTrue(strategies.completed(df).empty)             # so nothing trades on it

    def test_a_longer_gap_is_left_alone(self):
        import strategies
        df = self.fetch(yahoo(1, 2)); self.assertEqual(len(self.urls), 1); self.assertTrue(strategies.completed(df).empty)

    def test_a_failed_yahoo_download_is_not_replaced(self):
        self.assertTrue(self.fetch(NS(status_code=500)).empty); self.assertEqual(len(self.urls), 1)


if __name__ == '__main__':
    unittest.main()
