"""Account C's five real-money protections. Fake broker, fake keys: no network, no trades, no real money."""
import asyncio, datetime as dt, os, subprocess, sys, unittest
from dataclasses import replace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import yaml
import test_strategies as TS
from test_tax_ledger import Base
import accounts, cashout, live_gate as LG, mcp_client as M, mcp_test, risk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C = replace(accounts.ACCOUNT_C, api_key='live-key', secret_key='live-secret')
ALL_ON = {'DEPLOY_ACCOUNT': 'C', 'ENABLE_LIVE_C': '1', 'LIVE_C_CONFIRM': 'LIVE-C'}
NAMES = [*ALL_ON, 'KILL_LIVE_C', 'LIVE_C_MAX_NOTIONAL_PER_TRADE', 'LIVE_C_MAX_DAILY_SPEND']
WANT4 = {p: ('UNCLEAR',) for p in TS.COINS}
NOW = dt.datetime.now(dt.timezone.utc).isoformat()


def env(**kw):
    """Exactly these settings, and none of the others, whatever this computer has set."""
    return mock.patch.dict(os.environ, {**{n: '' for n in NAMES}, **kw})


def bought(usd, when=NOW, status='filled', **kw):
    return {'symbol': 'BTC/USD', 'side': 'buy', 'status': status, 'filled_qty': '1', 'filled_avg_price': str(usd), 'filled_at': when, **kw}


class Broker(TS.Broker):
    """Adds the order list the daily limit reads."""
    def __init__(self, today=(), number='PA1', fail_orders=False, buy_error=None, **kw):
        super().__init__(**kw)
        self.today, self.number, self.fail_orders, self.buy_error = list(today), number, fail_orders, buy_error

    async def call_tool(self, tool, args):
        if tool == 'get_orders' and args['status'] == 'all':
            return self._err('HTTP error 500') if self.fail_orders else self._ok({'result': self.today})
        if tool == 'get_account_info':
            return self._ok({'account_number': self.number, 'equity': self.eq[0], 'last_equity': self.eq[1], 'balance_asof': str(TS.YESTERDAY)})
        if tool == 'place_crypto_order' and args['side'] == 'buy' and self.buy_error:
            self.calls.append('buy tried')
            return self._err(self.buy_error)
        return await super().call_tool(tool, args)


class Gate(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(LG, 'KILL_FILE', LG.Path(self.tmp.name) / 'KILL_LIVE_C'); p.start(); self.addCleanup(p.stop)

    def run_c(self, broker, a=C, wants=WANT4, **kw):
        with env(**kw), mock.patch('instruments.crypto.asyncio.sleep', new=mock.AsyncMock()):
            return TS.Agent.go(self, broker, wants, a=a)

    def spent(self, b):
        return [round(float(x['qty']) * 100, 2) for x in b.buys if x.get('qty')]

    # 1. live switch
    def paper(self, a=C, **kw):
        with env(**kw):
            return mcp_test.server_params(a).env['ALPACA_PAPER_TRADE']

    def test_real_money_needs_every_setting(self):
        self.assertEqual(self.paper(**ALL_ON), 'false')
        self.assertEqual(self.paper(), 'true')                                  # default: paper
        self.assertEqual(self.paper(**{**ALL_ON, 'ENABLE_LIVE_C': ''}), 'true')
        for wrong in ('0', 'yes', 'true', ' '):
            self.assertEqual(self.paper(**{**ALL_ON, 'ENABLE_LIVE_C': wrong}), 'true', wrong)

    def test_switch_on_but_something_missing_refuses_to_connect(self):
        for name, wrong in (('DEPLOY_ACCOUNT', 'B'), ('DEPLOY_ACCOUNT', ''), ('LIVE_C_CONFIRM', ''), ('LIVE_C_CONFIRM', 'live-c')):
            with self.subTest(name=name, wrong=wrong), self.assertRaisesRegex(RuntimeError, name):
                self.paper(**{**ALL_ON, name: wrong})

    def test_a_and_b_can_never_reach_real_money(self):
        for a in (accounts.ACCOUNT_A, accounts.ACCOUNT_B):
            for deploy in ('A', 'B', 'C'):
                a2 = replace(a, api_key=f'key-{a.name}', secret_key='s')
                self.assertEqual(self.paper(a2, **{**ALL_ON, 'DEPLOY_ACCOUNT': deploy}), 'true')
        self.assertEqual([a.name for a in accounts.ACCOUNTS.values() if a.live], ['C'])

    def test_c_needs_its_own_keys(self):
        with self.assertRaisesRegex(RuntimeError, 'ALPACA_LIVE_API_KEY'):
            accounts.require_keys(replace(C, api_key='', secret_key=''))
        for other in ('A', 'B'):
            with mock.patch.dict(accounts.ACCOUNTS, {other: replace(accounts.ACCOUNTS[other], api_key='same')}), \
                    self.assertRaisesRegex(RuntimeError, 'needs its own'):
                accounts.require_keys(replace(C, api_key='same'))
        code = 'import accounts as a; print(repr(a.ACCOUNT_C.api_key))'          # paper keys never stand in
        out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True,
                             env={**os.environ, 'ALPACA_API_KEY': 'a', 'ALPACA_B_API_KEY': 'b', 'ALPACA_LIVE_API_KEY': ''})
        self.assertEqual(out.stdout.strip(), "''", out.stderr)

    def test_wrong_kind_of_account_is_refused(self):
        b = Broker(number='PA1')
        with self.assertRaisesRegex(RuntimeError, 'paper'):
            self.run_c(b, **ALL_ON)
        for number in ('123456789', ''):                                          # rehearsal must be on paper
            b = Broker(number=number)
            with self.assertRaises(RuntimeError):
                self.run_c(b)
            self.assertEqual(b.buys, [])

    def test_c_copies_b(self):
        for f in ('strategies', 'crypto_universe', 'max_concurrent', 'asset_classes', 'ordering'):
            self.assertEqual(getattr(accounts.ACCOUNT_C, f), getattr(accounts.ACCOUNT_B, f), f)

    # 2. emergency stop
    def test_emergency_stop_never_connects(self):
        def file_on(): LG.KILL_FILE.write_text('stop')
        for name, setup, kw in (('env', None, {'KILL_LIVE_C': '1'}), ('env word', None, {'KILL_LIVE_C': 'true'}), ('file', file_on, {})):
            with self.subTest(name):
                if setup: setup()
                b = Broker(); r = self.run_c(b, **ALL_ON, **kw)
                self.assertEqual((b.calls, b.buys, r['new_trades'], r['exits']), ([], [], 0, 0))
                self.assertIn('EMERGENCY STOP', r['summary'])
                with self.assertRaisesRegex(RuntimeError, 'emergency stop'):
                    self.paper(**ALL_ON, **kw)

    def test_emergency_stop_does_not_touch_b(self):
        LG.KILL_FILE.write_text('stop')
        self.assertEqual(self.run_c(Broker(), a=TS.acct(), KILL_LIVE_C='1')['new_trades'], 4)

    # 3. spending limits
    def test_at_most_100_per_buy_and_300_per_day(self):
        b = Broker(); r = self.run_c(b)
        self.assertEqual((r['new_trades'], len(b.stops)), (3, 3))
        self.assertTrue(all(0 < x <= 100 for x in self.spent(b)), self.spent(b)); self.assertLessEqual(sum(self.spent(b)), 300)
        self.assertIn('daily limit', self.out)

    def test_same_limits_with_real_money_on(self):
        b = Broker(number='123456789'); r = self.run_c(b, **ALL_ON)
        self.assertEqual(r['new_trades'], 3); self.assertLessEqual(max(self.spent(b)), 100); self.assertIn('REAL MONEY', self.out)

    def test_b_has_no_dollar_limits(self):
        b = Broker(); r = self.run_c(b, a=TS.acct())
        self.assertEqual(r['new_trades'], 4); self.assertGreater(min(self.spent(b)), 13000)

    def test_earlier_buys_today_count_and_yesterday_does_not(self):
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)).isoformat()
        for today, expect in (([bought(99), bought(99)], 1), ([bought(100)] * 3, 0), ([bought(5000, old)], 3),
                              ([{**bought(5000), 'side': 'sell'}], 3), ([bought(5000, status='canceled', filled_qty='0')], 3)):
            with self.subTest(today=today):
                self.assertEqual(self.run_c(Broker(today=today))['new_trades'], expect)

    def test_unfinished_or_unreadable_buys_count_as_a_full_buy(self):
        for o in (bought(0, status='new', filled_qty='0', filled_avg_price=None, filled_at=None, submitted_at=NOW),
                  bought(0, filled_avg_price=None), bought(99, when=None)):
            with self.subTest(o=o):
                self.assertEqual(self.run_c(Broker(today=[o]))['new_trades'], 2)

    def test_if_todays_spending_cannot_be_read_nothing_is_bought_but_coins_stay_protected(self):
        b = Broker(fail_orders=True, positions=[TS.held('ETHUSD')], bought=[('ETH/USD', 'rg-UNCLEAR-ETHUSD-20261220')])
        self.assertEqual((self.run_c(b)['new_trades'], len(b.stops)), (0, 1)); self.assertIn('no new buys', self.out)

    def test_a_buy_that_may_have_gone_through_still_counts(self):
        b = Broker(buy_error='HTTP error 504: timeout'); self.run_c(b)
        self.assertEqual(b.calls.count('buy tried'), 3)
        b = Broker(buy_error='HTTP error 403: refused'); self.run_c(b)      # clearly refused: nothing spent
        self.assertEqual(b.calls.count('buy tried'), 4)

    def test_limit_settings(self):
        with env(): self.assertEqual(LG.limits(), (100.0, 300.0))
        with env(LIVE_C_MAX_NOTIONAL_PER_TRADE='50', LIVE_C_MAX_DAILY_SPEND='80'): self.assertEqual(LG.limits(), (50.0, 80.0))
        for bad in ('abc', 'nan', 'inf', '-5', '0'):
            b = Broker()
            with self.assertRaisesRegex(RuntimeError, 'LIVE_C_MAX'): self.run_c(b, LIVE_C_MAX_DAILY_SPEND=bad)
            self.assertEqual(b.buys, [])

    def test_small_account_buys_less_than_the_limit(self):
        b = Broker(equity=300); self.run_c(b)
        self.assertAlmostEqual(self.spent(b)[0], 40, delta=.1)

    # 4. typed confirmation in the cloud
    def test_cloud_workflow_is_manual_confirmed_and_private_only(self):
        w = yaml.safe_load(open(os.path.join(ROOT, '.github/workflows/trade-c.yml')))
        self.assertEqual(list(w[True]), ['workflow_dispatch'])                    # YAML reads "on" as True
        steps = w['jobs']['trade']['steps']; first, agent = steps[0], next(s for s in steps if 'cron_once' in s.get('run', ''))
        self.assertNotIn('if', first)
        for confirm, private, ok in (('LIVE-C', 'true', 1), ('live-c', 'true', 0), ('', 'true', 0), ('LIVE-C', 'false', 0), ('LIVE-C', '', 0)):
            r = subprocess.run(['bash', '-e', '-c', first['run']], env={'PATH': os.environ['PATH'], 'CONFIRM': confirm, 'PRIVATE': private}, capture_output=True)
            self.assertEqual(r.returncode == 0, bool(ok), (confirm, private))
        self.assertEqual(agent['env']['ENABLE_LIVE_C'], '${{ vars.ENABLE_LIVE_C }}')   # off until the owner sets it
        self.assertEqual(agent['env']['LIVE_C_CONFIRM'], '${{ inputs.confirm }}')

    # 5. cash-out block
    def test_cash_out_refuses_c_before_connecting(self):
        for f in (cashout.preview, cashout.execute):
            with mock.patch('cashout.mcp_session', side_effect=AssertionError('connected')), self.assertRaisesRegex(RuntimeError, 'Account C'):
                asyncio.run(f(C, 50))


if __name__ == '__main__':
    unittest.main()
