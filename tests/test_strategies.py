"""The strategy rules, the labels, and what the agent does with them.
Fake broker and fake prices only: no network, no trades, no Discord."""
import asyncio, contextlib, datetime as dt, io, json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np, pandas as pd
from test_tax_ledger import Base, FakeBroker, coin_fee, fill, pos, usd_fee
import accounts, agent, config as C, mcp_client as M, regime as RG, strategies as ST

COINS = ('BTC/USD', 'ETH/USD', 'PAXG/USD', 'LINK/USD')
YESTERDAY = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)


def acct(strategies=ST.LABELS, **kw):
    return accounts.Account(name='B', api_key='k', secret_key='s', asset_classes=('crypto',),
                            max_concurrent=6, crypto_universe=COINS, strategies=strategies, **kw)


def walk(seed, n=500, drift=0.0, vol=0.03):
    """A repeatable random price history ending today."""
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(drift, vol, n)))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({'open': o, 'high': np.maximum(o, c) * 1.01, 'low': np.minimum(o, c) * .99, 'close': c},
                        index=pd.date_range(end=YESTERDAY + dt.timedelta(days=1), periods=n))


DOWN = walk(1, 300, drift=-0.01, vol=0.004)            # steady fall: MOMENTUM never buys this


class Broker(FakeBroker):
    """Remembers buy ids like Alpaca does, and refuses a repeated one."""
    def __init__(self, bought=(), equity=100000, last_equity=None, **kw):
        super().__init__(**kw)
        self.buys = [{'symbol': s, 'side': 'buy', 'status': 'filled', 'filled_qty': '1', 'id': f'o{i}',
                      'filled_at': f'2026-12-{i + 1:02d}T00:00:00Z', 'client_order_id': c}
                     for i, (s, c) in enumerate(bought)]
        self.stops, self.eq = [], (equity, equity if last_equity is None else last_equity)

    async def call_tool(self, tool, args):
        if tool == 'get_account_info':
            return self._ok({'account_number': 'PA1', 'equity': self.eq[0], 'last_equity': self.eq[1], 'balance_asof': str(YESTERDAY)})
        if tool == 'get_orders':
            return self._ok({'result': self.stops if args['status'] == 'open' else self.buys[::-1]})
        if tool == 'cancel_order_by_id':
            self.stops = [o for o in self.stops if o['id'] != args['order_id']]
            return self._ok({})
        if tool == 'place_crypto_order' and args['side'] == 'sell':
            self.stops.append({**args, 'id': f'stop{len(self.stops)}'})
            return self._ok({'id': 's', 'status': 'accepted'})
        if tool == 'place_crypto_order':
            cid = args.get('client_order_id')
            if cid in [b['client_order_id'] for b in self.buys]:
                return self._ok({'error': {'message': 'client_order_id must be unique', 'http_status': 422}})
            sym = args['symbol'].replace('/', '')
            self.buys.append({'symbol': args['symbol'], 'side': 'buy', 'status': 'filled', 'id': 'n', 'qty': args['qty'],
                              'filled_qty': args['qty'], 'filled_at': '2026-12-30T00:00:00Z', 'client_order_id': cid})
            self.positions.append({**pos(sym, float(args['qty']), 100, 100), 'unrealized_plpc': '0'})
            self.orders[cid] = {'id': cid, 'status': 'filled', 'filled_qty': args['qty'], 'filled_avg_price': '100'}
            return self._ok({'id': cid, 'status': 'accepted'})
        return await super().call_tool(tool, args)


def held(sym, plpc=0.0):
    return {**pos(sym, 10, 100 * (1 + plpc), 100), 'unrealized_plpc': str(plpc)}


class Rules(unittest.TestCase):
    def test_market_type_matches_the_regime_classifier(self):
        for seed in range(6):
            d = walk(seed, drift=(-.002, 0, .002)[seed % 3], vol=(.01, .03)[seed % 2]); f = ST.features(d)
            for i in range(130, 500, 23):
                self.assertEqual(f['regime'].iloc[i - 1], RG.classify(d.iloc[:i]).regime, (seed, i))

    def test_momentum_column_matches_the_live_signal(self):
        import signals
        d = walk(3, drift=.002); f = ST.features(d)
        for i in range(130, 500, 11):
            s = signals.signal(d.iloc[:i])
            self.assertEqual(bool(f['MOMENTUM'].iloc[i - 1]), s['direction'] == 'bull' and s['confidence'] >= C.MIN_CONFIDENCE)

    def test_each_buy_rule_means_what_the_design_says(self):
        seen = set()
        for seed in range(60):
            f = ST.features(walk(seed, drift=(-.002, 0, .002)[seed % 3], vol=(.01, .03)[seed % 2]))
            low, high = f['low'].rolling(20).min(), f['high'].rolling(20).max(); p = (f['close'] - low) / (high - low)
            checks = {'BREAKOUT': f['close'] > f['high'].shift().rolling(20).max(), 'DIP': (f['RSI'] < 30) & (p <= .351),
                      'GRID': p <= .251, 'UNCLEAR': f['regime'] == 'transitional',
                      'DOWNTREND': (f['EMA_fast'] < f['EMA_slow']) & (f['RSI'] >= 30) & (f['RSI'].shift() < 30)}
            for label, rule in checks.items():
                days = f[label].astype(bool)
                self.assertTrue(rule[days].all(), label)
                seen |= {label} if days.any() else set()
        self.assertEqual(seen, set(checks))                     # every rule really fired in the samples

    def test_no_rule_uses_future_prices(self):
        d = walk(5); full = ST.features(d); cols = list(ST.LABELS) + ['at_average', 'range_top']
        for i in (200, 333, 450):
            self.assertEqual(ST.features(d.iloc[:i])[cols].iloc[-1].tolist(), full[cols].iloc[i - 1].tolist())

    def test_only_completed_days_count_and_old_prices_are_refused(self):
        d = walk(2)
        self.assertEqual(ST.completed(d).index[-1].date(), YESTERDAY)
        self.assertTrue(ST.completed(d.iloc[:-2]).empty)          # yesterday is missing
        self.assertTrue(ST.completed(pd.DataFrame()).empty)

    def test_labels_survive_a_round_trip_and_junk_is_ignored(self):
        self.assertEqual(ST.read_id(ST.order_id('DIP', 'LINK/USD', dt.date(2026, 12, 27))), ('DIP', dt.date(2026, 12, 27)))
        self.assertEqual(ST.read_id(ST.order_id('MOMENTUM', 'BTC/USD'))[0], 'MOMENTUM')
        for junk in (None, '', 'abdf93b0-7e57-412f-8a52-d2318990fbc9', 'rg-NOPE-BTCUSD-20261227', 'rg-DIP-BTCUSD-xx'):
            self.assertIsNone(ST.read_id(junk))

    def test_accounts(self):
        self.assertEqual(accounts.ACCOUNT_B.strategies, ST.LABELS)
        self.assertEqual(accounts.Account(name='C', api_key='', secret_key='').strategies, ('MOMENTUM',))
        self.assertEqual(accounts.ACCOUNT_A.asset_classes, ('option',))


class Agent(Base):
    def go(self, broker, wants=None, a=None, prices=None, regimes=None):
        """wants: {pair: (labels,)} on completed days. MOMENTUM sees `prices` (a steady fall by default)."""
        @contextlib.asynccontextmanager
        async def session(_=None):
            yield broker
        views = lambda p, now=None: ST.View(p, (regimes or {}).get(p, 'downtrend'), (wants or {}).get(p, ()), YESTERDAY, 100.0, True)
        self.sent, out = [], io.StringIO()
        with mock.patch('mcp_client.mcp_session', session), mock.patch('notify.send', self.sent.append), \
                mock.patch('regime._DIR', self.tmp.name), mock.patch('config.LOG_DIR', C.Path(self.tmp.name)), \
                mock.patch('strategies.view', views), mock.patch('config.REGIME_ENABLE', False), contextlib.redirect_stdout(out), \
                mock.patch('data.fetch_bars', side_effect=lambda s, *_: (prices or {}).get(s, DOWN)):
            r = asyncio.run(agent.run_live(a or acct()))
        self.out = out.getvalue()
        return r

    def test_every_strategy_buys_with_its_label_full_size_and_a_stop(self):
        for label in ST.LABELS[1:]:
            with self.subTest(label):
                b = Broker(); r = self.go(b, {'ETH/USD': (label,)})
                self.assertIn(f'ETH/USD [{label}]', r['summary'])
                self.assertEqual(ST.read_id(b.buys[-1]['client_order_id']), (label, YESTERDAY))
                self.assertAlmostEqual(float(b.buys[-1]['qty']) * 100, 100000 * .02 / .15, delta=1)
                self.assertEqual([(o['type'], o['stop_price']) for o in b.stops], [('stop_limit', '85.0')])
                self.assertIn(f'[{label}]', self.sent[-1])

    def test_priority_when_two_want_the_same_coin(self):
        b = Broker(); self.go(b, {'ETH/USD': ('GRID', 'DOWNTREND')})
        self.assertEqual([ST.read_id(x['client_order_id'])[0] for x in b.buys], ['GRID'])

    def test_momentum_goes_first_and_is_labelled(self):
        c = [100 + .3 * i + (3 if i % 2 else -3) for i in range(300)]
        up = pd.DataFrame({'open': c, 'high': c, 'low': c, 'close': c}, index=DOWN.index)
        b = Broker(); r = self.go(b, {'BTC/USD': ('UNCLEAR',)}, prices={'BTC/USD': up})
        self.assertIn('BTC/USD [MOMENTUM]', r['summary']); self.assertEqual(r['new_trades'], 1)

    def test_a_held_coin_is_not_bought_again(self):
        b = Broker(positions=[held('ETHUSD')], bought=[('ETH/USD', 'rg-DIP-ETHUSD-20261220')])
        self.assertEqual(self.go(b, {'ETH/USD': ('UNCLEAR',)})['new_trades'], 0)

    def test_no_second_buy_on_the_same_signal_after_a_stop_out(self):
        b = Broker(bought=[('ETH/USD', ST.order_id('UNCLEAR', 'ETH/USD', YESTERDAY))])
        r = self.go(b, {'ETH/USD': ('UNCLEAR',)})
        self.assertEqual((r['new_trades'], len(b.buys)), (0, 1)); self.assertIn('already bought', self.out)

    def test_each_label_sells_at_its_own_gain(self):
        for label, gain, sold in (('UNCLEAR', .11, 1), ('DOWNTREND', .11, 0), ('DOWNTREND', .21, 1), ('BREAKOUT', .21, 0),
                                  ('BREAKOUT', .31, 1), ('MOMENTUM', .21, 0), ('MOMENTUM', .31, 1), ('DIP', .5, 0)):
            with self.subTest(label=label, gain=gain):
                b = Broker(positions=[held('ETHUSD', gain)], prices={'ETHUSD': 100}, bought=[('ETH/USD', f'rg-{label}-ETHUSD-20261220')])
                with mock.patch('strategies.sell_rule_met', return_value=False):
                    r = self.go(b)
                self.assertEqual(r['exits'], sold)
                if sold:
                    self.assertIn(f'SOLD ETH/USD [{label}] +{gain:.0%}', r['summary'])

    def test_daily_sell_rules_need_a_day_completed_after_the_buy(self):
        rising = walk(4, 300, drift=.01, vol=.004)                # closes above its average every day
        for label in ('DIP', 'GRID'):
            for bought_on, sells in ((YESTERDAY, False), (YESTERDAY - dt.timedelta(days=1), True)):
                with self.subTest(label=label, sells=sells), mock.patch('data.fetch_bars', return_value=rising):
                    self.assertEqual(ST.sell_rule_met(label, 'ETH/USD', bought_on), sells)

    def test_backup_stop_works_for_every_label(self):
        for label in ST.LABELS:
            b = Broker(positions=[held('ETHUSD', -.16)], prices={'ETHUSD': 84}, bought=[('ETH/USD', f'rg-{label}-ETHUSD-20261220')])
            self.assertEqual(self.go(b)['exits'], 1, label)

    def test_newest_buy_decides_the_label(self):
        b = Broker(positions=[held('ETHUSD', .11)], prices={'ETHUSD': 111}, bought=[
            ('ETH/USD', 'rg-MOMENTUM-ETHUSD-20261201T000000'), ('ETH/USD', 'rg-UNCLEAR-ETHUSD-20261220'), ('BTC/USD', 'rg-DIP-BTCUSD-20261221')])
        self.assertIn('[UNCLEAR]', self.go(b)['summary'])

    def test_missing_label_is_treated_as_momentum_and_reported(self):
        b = Broker(positions=[held('ETHUSD', .11)], bought=[('ETH/USD', 'abdf93b0-7e57')])
        r = self.go(b)
        self.assertEqual(r['exits'], 0); self.assertIn('ETH=MOMENTUM?', r['summary']); self.assertIn('no readable label', self.out)

    def test_every_coin_is_listed_with_its_label_or_cash(self):
        b = Broker(positions=[held('ETHUSD')], bought=[('ETH/USD', 'rg-DIP-ETHUSD-20261220')])
        with mock.patch('strategies.sell_rule_met', return_value=False):
            r = self.go(b)
        self.assertIn('coins: BTC=CASH, ETH=DIP, PAXG=CASH, LINK=CASH', r['summary']); self.assertNotIn('|', r['summary'])

    def test_market_change_is_announced_once(self):
        self.go(Broker()); self.assertEqual(len(self.sent), 1)
        self.go(Broker()); self.assertEqual(self.sent, [])
        self.go(Broker(), regimes={'BTC/USD': 'uptrend'}); self.assertIn('downtrend → **uptrend**', self.sent[0])
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, 'regime-state-B.json')))

    def test_momentum_only_account_ignores_the_new_strategies(self):
        b = Broker(); r = self.go(b, {'ETH/USD': ST.LABELS[1:]}, a=acct(('MOMENTUM',)))
        self.assertEqual((r['new_trades'], self.sent), (0, [])); self.assertNotIn('coins:', r['summary'])

    def test_switched_off_strategy_stops_buying_but_keeps_its_sell_rule(self):
        b = Broker(positions=[held('ETHUSD', .11)], prices={'ETHUSD': 111}, bought=[('ETH/USD', 'rg-UNCLEAR-ETHUSD-20261220')])
        r = self.go(b, {'BTC/USD': ('UNCLEAR',)}, a=acct(('MOMENTUM', 'DIP')))
        self.assertEqual((r['exits'], r['new_trades']), (1, 0))

    def test_daily_loss_stop_blocks_new_buys(self):
        want = {'ETH/USD': ('UNCLEAR',)}
        self.assertEqual(self.go(Broker(equity=94000, last_equity=100000), want)['new_trades'], 0)
        self.assertEqual(self.go(Broker(equity=96000, last_equity=100000), want)['new_trades'], 1)

    def options_run(self, equity, last_equity):
        """One live run of Account A's real settings with one buy candidate. Returns (result, buys, exit checks)."""
        buys, exits = [], []

        class Options:
            async def get_positions(self, s): return []
            async def manage_exits(self, s, positions, rm): exits.append(1); return 0
            async def scan_and_enter(self, s, sym, sig, price, rm): buys.append(sym); return f'1x {sym}'
        h = Options()
        with mock.patch('agent._handlers', return_value=[(h, ('SPY',), 'option')]), mock.patch('agent.market_open', return_value=True), \
                mock.patch('agent._ranked_signals', return_value=([(.9, h, 'option', 'SPY', {'direction': 'bull'}, 500.0)], [])):
            r = self.go(Broker(equity=equity, last_equity=last_equity), a=accounts.ACCOUNT_A)
        return r, buys, exits

    def test_daily_loss_stop_works_on_account_a(self):
        for equity, bought in ((94000, []), (95000, []), (96000, ['SPY']), (101000, ['SPY'])):
            with self.subTest(equity=equity):
                r, buys, exits = self.options_run(equity, 100000)
                self.assertEqual((buys, exits), (bought, [1]))          # exits are checked either way
        self.assertNotIn('daily loss', self.out)
        self.options_run(94000, 100000); self.assertIn('daily loss limit hit (-6.0%)', self.out)

    def test_missing_last_close_is_reported_and_does_not_block(self):
        for missing in (0, ''):
            _, buys, _ = self.options_run(94000, missing)
            self.assertEqual(buys, ['SPY']); self.assertIn('daily loss stop not checked', self.out)

    def test_label_lookup_failure_keeps_the_stop_in_place(self):
        b = Broker(positions=[held('ETHUSD', .11)]); real = b.call_tool

        async def flaky(tool, args):
            return b._err('HTTP error 500') if tool == 'get_orders' and args['status'] != 'open' else await real(tool, args)
        b.call_tool = flaky
        self.assertEqual(self.go(b)['exits'], 0); self.assertEqual(len(b.stops), 1)


    def test_error_in_a_daily_sell_rule_keeps_the_stop_in_place(self):
        b = Broker(positions=[held('ETHUSD', .05)], bought=[('ETH/USD', 'rg-DIP-ETHUSD-20261220')])
        with mock.patch('strategies.features', side_effect=ValueError('bad data')):
            self.assertEqual(self.go(b)['exits'], 0)
        self.assertEqual(len(b.stops), 1)


class Results(Base):
    def test_profit_per_strategy_is_net_of_fees(self):
        import strategy_results as SR
        orders = [{'id': 'a', 'client_order_id': 'rg-DIP-BTCUSD-20260101'}, {'id': 'b', 'client_order_id': 'rg-UNCLEAR-ETHUSD-20260101'},
                  {'id': 'c', 'client_order_id': 'rg-DIP-BTCUSD-20260301'}, {'id': 'd', 'client_order_id': 'old'}]
        fl = [fill('a', 'buy', 1, 100, '2026-01-01T15:00:00Z'), fill('s1', 'sell', .99, 150, '2026-02-01T15:00:00Z'),
              fill('b', 'buy', 1, 100, '2026-02-02T15:00:00Z', 'ETH/USD'), fill('s2', 'sell', 1, 85, '2026-02-03T15:00:00Z', 'ETH/USD'),
              fill('c', 'buy', 1, 100, '2026-03-01T15:00:00Z'), fill('d', 'buy', 1, 10, '2026-03-01T15:00:00Z', 'LINK/USD')]
        t = SR.tally(fl, [coin_fee(.01, '2026-01-01T15:00:02Z'), usd_fee(.5, '2026-02-01T15:00:02Z')], orders)
        self.assertEqual({k: (v['closed'], v['wins'], round(v['pnl'], 2), v['open']) for k, v in t.items()},
                         {'DIP': (1, 1, 48.0, 1), 'UNCLEAR': (1, 0, -15.0, 0), 'BEFORE LABELS': (0, 0, 0, 1)})


if __name__ == '__main__':
    unittest.main()
