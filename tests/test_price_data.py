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


if __name__ == '__main__':
    unittest.main()
