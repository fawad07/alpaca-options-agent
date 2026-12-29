"""One group of tests per problem found in the 2026-12-29 code review.
Fake broker and fake prices only: no network, no trades, no Discord."""
import asyncio, contextlib, datetime as dt, io, json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_strategies as TS
from test_account_c import C, ALL_ON, env
from test_tax_ledger import ACCT, Base, fill, pos
import accounts, agent, capital, cashout, destinations, flatten, harvest, ledger as LG, live_gate, mcp_client as M

run, A = asyncio.run, accounts.ACCOUNT_A
TODAY, LAST_CLOSE = TS.YESTERDAY + dt.timedelta(days=1), TS.YESTERDAY


def moved(kind, amount, day=TODAY, **kw):
    return {'id': f'{kind}{amount}{day}', 'activity_type': kind, 'date': f'{day}', 'net_amount': str(amount), 'status': 'executed', **kw}


def stock(sym='SPY', qty=100, price=735.0, entry=774.76):
    return {**pos(sym, qty, price, entry), 'asset_class': 'us_equity'}


def option(sym, qty=1, plpc=0.0):
    return {**pos(sym, qty, 10, 10), 'asset_class': 'us_option', 'unrealized_plpc': str(plpc)}


class Broker(TS.Broker):
    def __init__(self, clock=True, transfers=(), number='PA1', **kw):
        super().__init__(**kw)
        self.clock, self.transfers, self.number, self.args = clock, transfers, number, []

    async def call_tool(self, tool, args):
        self.args.append((tool, args))
        if tool == 'get_clock':
            return self._err('HTTP error 500') if self.clock is None else self._ok({'is_open': self.clock})
        if tool == 'get_account_info':
            return self._ok({'account_number': self.number, 'equity': self.eq[0], 'last_equity': self.eq[1], 'cash': '100',
                             'balance_asof': f'{LAST_CLOSE}'})
        if tool == 'get_account_activities' and 'CSD' in args['activity_types']:
            return self._err('HTTP error 500') if self.transfers is None else self._ok({'result': list(self.transfers)})
        return await super().call_tool(tool, args)


class Case(Base):
    def go(self, broker, wants=None, **kw):
        return TS.Agent.go(self, broker, wants, **kw)

    def options(self, broker, symbols=('SPY', 'QQQ', 'MSFT')):
        """A live run of Account A with a buy signal on each symbol. Returns (result, symbols it tried to buy)."""
        from instruments.options import OptionsHandler
        h, tried = OptionsHandler(), []

        async def enter(s, sym, sig, price, rm):
            tried.append(sym); rm.open_positions += 1
            return f'1x {sym}'
        h.scan_and_enter = enter
        ranked = [(.9, h, 'option', s, {'direction': 'bear'}, 500.0) for s in symbols]
        with mock.patch('agent._handlers', return_value=[(h, symbols, 'option')]), \
                mock.patch('agent._ranked_signals', return_value=(ranked, [])):
            return self.go(broker, a=A), tried


class OnePositionPerSymbol(Case):
    def test_a_held_option_blocks_another_on_the_same_stock(self):
        b = Broker(positions=[option('SPY270122P00730000', 3), option('QQQ270115P00675000')])
        self.assertEqual(self.options(b)[1], ['MSFT'])

    def test_an_option_sold_this_run_is_not_bought_again_in_the_same_run(self):
        b = Broker(positions=[option('SPY270122P00730000', plpc=-.6)], prices={'SPY270122P00730000': 4})
        r, tried = self.options(b, ('SPY', 'MSFT'))
        self.assertEqual((r['exits'], tried), (1, ['MSFT']))

    def test_names_that_only_look_alike_do_not_block(self):
        self.assertEqual(self.options(Broker(positions=[option('SPYG270122P00073000')]), ('SPY',))[1], ['SPY'])

    def test_underlying(self):
        for sym, want in (('SPY270122P00730000', 'SPY'), ('BRKB270115C00500000', 'BRKB'), ('ETH/USD', 'ETHUSD'), ('SPY', 'SPY')):
            self.assertEqual(M.underlying(sym), want)


class MarketHours(Case):
    def at(self, broker, when):
        """agent's time-of-day check would say `when`; Alpaca's clock says broker.clock."""
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None): return when.replace(tzinfo=tz)
        with mock.patch('agent.datetime', Clock):
            return self.options(broker, ('SPY',))
    CHRISTMAS, SUNDAY = dt.datetime(2026, 12, 25, 11, 0), dt.datetime(2026, 12, 27, 11, 0)

    def test_holiday_does_nothing_and_says_closed(self):
        b = Broker(clock=False, positions=[option('QQQ270115P00675000', plpc=-.6)])
        r, tried = self.at(b, self.CHRISTMAS)
        self.assertEqual((tried, r['exits'], r['market']), ([], 0, 'closed'))
        self.assertNotIn('close_position', b.calls); self.assertIn('market closed', r['summary'])

    def test_alpacas_clock_wins_when_it_says_open(self):
        r, tried = self.at(Broker(clock=True), self.SUNDAY)
        self.assertEqual((tried, r['market']), (['SPY'], 'open'))

    def test_if_the_clock_cannot_be_read_the_time_check_is_used_and_reported(self):
        self.assertEqual(self.at(Broker(clock=None), self.SUNDAY)[1], []); self.assertIn("Alpaca's clock", self.out)
        self.assertEqual(self.at(Broker(clock=None), dt.datetime(2026, 12, 29, 11, 0))[1], ['SPY'])

    def test_crypto_still_trades_when_the_stock_market_is_closed(self):
        self.assertEqual(self.go(Broker(clock=False), {'ETH/USD': ('UNCLEAR',)})['new_trades'], 1)


class DailyLossAndTransfers(Case):
    WANT = {'ETH/USD': ('UNCLEAR',)}

    def buys(self, equity, last, transfers, a=None, **kw):
        with env():
            return self.go(Broker(equity=equity, last_equity=last, transfers=transfers, **kw), self.WANT, a=a or TS.acct())['new_trades']

    def test_a_deposit_does_not_hide_a_loss(self):
        self.assertEqual(self.buys(1000, 1000, [moved('CSD', 100)]), 0)         # really down about 9%
        self.assertIn('daily loss limit hit (-9.1%)', self.out)

    def test_a_withdrawal_is_not_a_loss(self):
        for row in (moved('CSW', -100), moved('CSW', 100), moved('JNLC', -100)):
            self.assertEqual(self.buys(900, 1000, [row]), 1, row)

    def test_only_transfers_after_the_last_close_count(self):
        self.assertEqual(self.buys(1000, 1000, [moved('CSD', 100, LAST_CLOSE)]), 1)
        self.assertEqual(self.buys(1000, 1000, [moved('CSD', 100, status='canceled')]), 1)

    def test_unreadable_transfers_stop_c_buying_but_not_b(self):
        self.assertEqual(self.buys(1000, 1000, None), 1); self.assertIn('deposits and withdrawals', self.out)
        self.assertEqual(self.buys(1000, 1000, None, a=C), 0); self.assertIn('no new buys', self.out)
        self.assertEqual(self.buys(1000, 1000, [], a=C), 1)


class DiscordReturn(Case):
    def message(self, equity, a=None, **kw):
        with env(**kw):
            self.go(Broker(equity=equity, last_equity=equity, number='PA1' if not kw else '9'), {'ETH/USD': ('UNCLEAR',)}, a=a or TS.acct())
        return next(m for m in self.sent if 'Equity' in m)

    def test_uses_the_accounts_own_starting_amount(self):
        capital.save_state({'B': {'contributed': 104312.26, 'withdrawn': 0.0}, 'C': {'contributed': 1000.0, 'withdrawn': 0.0}})
        self.assertIn('-2.22%', self.message(102000)); self.assertIn('+5.00%', self.message(1050, C))

    def test_c_shows_no_percentage_until_its_amount_is_recorded(self):
        m = self.message(1000, C); self.assertNotIn('%', m); self.assertIn('$1,000', m)

    def test_withdrawn_cash_is_counted_once(self):
        capital.save_state({n: {'contributed': 1000.0, 'withdrawn': 200.0} for n in 'BC'})
        self.assertIn('+10.00%', self.message(1100))                    # paper: the $200 never left the account
        self.assertIn('+10.00%', self.message(900, C, **ALL_ON))        # real money: it did


class StopAddedDuringARun(Case):
    def test_finished_trades_are_still_reported(self):
        """The emergency stop appears just after C buys, with real money on and C's starting amount recorded."""
        capital.save_state({'C': {'contributed': 1000.0, 'withdrawn': 0.0}})
        kill = live_gate.Path(self.tmp.name) / 'KILL_LIVE_C'

        class StopAfterBuy(Broker):
            async def call_tool(self, tool, args):
                out = await super().call_tool(tool, args)
                if tool == 'place_crypto_order' and args['side'] == 'buy':
                    kill.write_text('stop')
                return out
        with env(**ALL_ON), mock.patch.object(live_gate, 'KILL_FILE', kill):
            r = self.go(StopAfterBuy(equity=1050, last_equity=1050, number='9'), {'ETH/USD': ('UNCLEAR',)}, a=C)
            self.assertTrue(kill.exists())
        self.assertIn('BOUGHT', r['summary']); self.assertEqual(r['new_trades'], 1)
        m = next(m for m in self.sent if 'Bought' in m); self.assertIn('+5.00%', m)


class CashOutTwice(Base):
    """The fake account has $1,000 equity, $100 of it cash."""
    def setUp(self):
        super().setUp()
        self.broker.positions = [pos('BTC/USD', 9, 100, 90)]; self.broker.prices = {'BTC/USD': 100}

    def test_withdrawn_cash_is_not_free_cash_any_more(self):
        self.assertEqual(run(cashout.facts(ACCT))['free_cash'], 100)
        self.assertTrue(run(cashout.execute(ACCT, 60))['executed'])
        self.assertEqual(run(cashout.facts(ACCT))['free_cash'], 40)
        p = run(cashout.preview(ACCT, 100))                                     # used to say "covered by cash"
        self.assertEqual((p['sold'], p['shortfall'], p['sell_plan'][0]['sell_value'], p['free_cash_after']), (True, 60, 60, 0))

    def test_cannot_withdraw_more_than_is_left(self):
        capital.save_state({'B': {'withdrawn': 950.0}})
        self.assertNotIn('error', run(cashout.preview(ACCT, 50)))
        r = run(cashout.execute(ACCT, 51)); self.assertIn('$50.00', r['error'])
        self.assertEqual((capital.withdrawn('B'), self.broker.orders), (950, {}))

    def test_free_cash_is_never_below_zero(self):
        capital.save_state({'B': {'withdrawn': 300.0}})
        self.assertEqual(run(cashout.facts(ACCT))['free_cash'], 0)

    def test_real_withdrawals_are_not_subtracted_again(self):
        capital.save_state({'C': {'withdrawn': 60.0}})
        with env(**ALL_ON):
            self.assertEqual(run(cashout.facts(C))['free_cash'], 100)


class Loop(unittest.TestCase):
    def test_one_failed_pass_does_not_end_the_loop(self):
        class Stop(BaseException): pass
        out = io.StringIO()
        with mock.patch('agent.run_once', side_effect=[ConnectionError('no network'), {}, Stop()]) as once, \
                mock.patch('agent.time.sleep') as sleep, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.assertRaises(Stop):
            agent.loop(900)
        self.assertEqual((once.call_count, sleep.call_count), (3, 2)); self.assertIn('no network', out.getvalue())


class FlattenStock(Base):
    def test_shares_are_sold_too(self):
        self.broker.positions = [stock(), pos('BTC/USD', 1, 100, 90)]; self.broker.prices = {'SPY': 735, 'BTC/USD': 100}
        out = run(flatten.execute(ACCT, fee_wait=0))
        self.assertEqual(({x['symbol'] for x in out['sold']}, out['complete']), ({'SPY', 'BTC/USD'}, True))
        self.assertTrue(any('SPY' in n and 'crypto only' in n for n in out['notes']), out['notes'])

    def test_unsold_shares_are_not_called_complete(self):
        self.broker.positions = [stock()]; self.broker.refuse = {'SPY'}
        out = run(flatten.execute(ACCT, fee_wait=0))
        self.assertFalse(out['complete']); self.assertIn('SPY NOT sold', out['failed'][0])

    def test_preview_lists_shares(self):
        self.broker.positions = [stock()]
        p = run(flatten.preview(ACCT))
        self.assertEqual([(l['symbol'], l['proceeds'], l['realized']) for l in p['legs']], [('SPY', 73500.0, -3976.0)])


class Flaky(Broker):
    """Chosen reads fail: fail(tool, how many calls of that tool so far, broker) -> True."""
    def __init__(self, fail, **kw):
        super().__init__(**kw); self.fail, self.n = fail, {}

    async def call_tool(self, tool, args):
        self.n[tool] = self.n.get(tool, 0) + 1
        if self.fail(tool, self.n[tool], self):
            self.calls.append(tool)
            return self._err('HTTP error 500')
        return await super().call_tool(tool, args)


class ErrorsDuringTrading(Case):
    def test_one_failed_option_lookup_does_not_lose_the_report(self):
        from instruments.options import OptionsHandler
        h = OptionsHandler()

        async def enter(s, sym, sig, price, rm):
            if sym == 'QQQ':
                raise M.BrokerError('get_option_contracts:\nHTTP error 500')
            rm.open_positions += 1
            return f'1x {sym}'
        h.scan_and_enter = enter
        ranked = [(.9, h, 'option', s, {'direction': 'bear'}, 500.0) for s in ('SPY', 'QQQ', 'MSFT')]
        with mock.patch('agent._handlers', return_value=[(h, (), 'option')]), \
                mock.patch('agent._ranked_signals', return_value=(ranked, [])):
            r = self.go(Broker(), a=A)
        self.assertEqual(r['new_trades'], 2)
        self.assertIn('BOUGHT 1x SPY; 1x MSFT', r['summary']); self.assertIn('QQQ', r['summary']); self.assertNotIn('\n', r['summary'])
        self.assertTrue(any('1x MSFT' in m and 'QQQ' in m for m in self.sent), self.sent)

    def test_a_failed_look_after_a_coin_buy_still_gets_its_stop(self):
        once = []                                                               # only the first look after the buy fails
        b = Flaky(lambda t, n, b: t == 'get_all_positions' and b.buys and not once and not once.append(1))
        r = self.go(b, {'ETH/USD': ('UNCLEAR',)})
        self.assertTrue(once); self.assertIn('BOUGHT', r['summary']); self.assertEqual(len(b.stops), 1)

    def test_coin_buys_are_reported_even_if_positions_stay_unreadable(self):
        b = Flaky(lambda t, n, b: t == 'get_all_positions' and b.buys)
        r = self.go(b, {'ETH/USD': ('UNCLEAR',), 'BTC/USD': ('UNCLEAR',)})
        self.assertEqual((len(b.buys), r['new_trades']), (2, 2)); self.assertIn('ETH/USD', r['summary'])

    def test_an_unconfirmed_buy_that_cannot_be_checked_is_mentioned(self):
        class Timeout(Flaky):
            async def call_tool(self, tool, args):
                out = await super().call_tool(tool, args)
                return self._err('timed out') if tool == 'place_crypto_order' and args['side'] == 'buy' else out
        r = self.go(Timeout(lambda t, n, b: t == 'get_all_positions' and b.buys), {'ETH/USD': ('UNCLEAR',)})
        self.assertEqual(r['new_trades'], 0); self.assertRegex(r['summary'], 'ETH/USD.*could not be confirmed')

    def test_a_failed_sell_check_is_reported_and_nothing_is_bought(self):
        b = Flaky(lambda t, n, b: t == 'get_all_positions' and n == 3, positions=[TS.held('BTCUSD')])
        r = self.go(b, {'ETH/USD': ('UNCLEAR',)})
        self.assertIn('sell check failed', r['summary']); self.assertEqual(b.buys, [])


class OldOptionCleanup(Case):
    def test_a_failed_read_does_not_skip_the_coin_sell_rules(self):
        for bad in (2, 3):                                                      # the read before the closes, and after
            with self.subTest(bad):
                b = Flaky(lambda t, n, b: t == 'get_all_positions' and n == bad, prices={'BTCUSD': 80, 'SPY270122P00730000': 5},
                          positions=[TS.held('BTCUSD', -.2), TS.held('ETHUSD'), option('SPY270122P00730000')])
                r = self.go(b)
                self.assertIn('SOLD BTC/USD', r['summary']); self.assertIn('old option', r['summary'])
                self.assertEqual([o['symbol'] for o in b.stops], ['ETH/USD'])   # the missing stop is put back


class RealWithdrawals(Case):
    """$1,000 put in, $200 withdrawn, $800 left."""
    def c(self, equity, real, number):
        capital.save_state({'C': {'contributed': 1000.0, 'withdrawn': 200.0}})
        with env(**(ALL_ON if real else {})):
            return self.go(Broker(equity=equity, last_equity=800, number=number), {'ETH/USD': ('UNCLEAR',)}, a=C)

    def test_real_money_sizes_from_what_is_left(self):
        self.c(800, True, '9'); self.assertIn('risk/trade $16', self.out)

    def test_a_small_real_drop_does_not_block_buys(self):
        self.assertEqual(self.c(770, True, '9')['new_trades'], 1)               # down 3.75%, not 5%

    def test_paper_still_takes_the_withdrawal_off(self):
        self.c(800, False, 'PA1'); self.assertIn('risk/trade $12', self.out)


class FlattenEverything(Case):
    def flat(self, b, **kw):
        self.broker = b
        return run(flatten.execute(ACCT, fee_wait=0, **kw))

    def order(self, sym='ETH/USD', oid='buy1'):
        return {'id': oid, 'symbol': sym, 'side': 'buy', 'type': 'market'}

    def test_an_open_buy_is_cancelled_when_nothing_is_held(self):
        b = Broker(); b.stops = [self.order()]
        out = self.flat(b); self.assertEqual((b.stops, out['complete'], out['sold']), ([], True, []))

    def test_a_buy_that_fills_during_the_cancel_is_sold(self):
        class Fills(Broker):
            async def call_tool(self, tool, args):
                if tool in ('cancel_all_orders', 'cancel_order_by_id') and self.stops:
                    self.stops = []; self.positions.append(pos('ETHUSD', 1, 100, 100))
                return await super().call_tool(tool, args)
        b = Fills(prices={'ETH/USD': 100}); b.stops = [self.order()]
        out = self.flat(b); self.assertEqual(([x['symbol'] for x in out['sold']], b.positions, out['complete']), (['ETHUSD'], [], True))

    def test_a_buy_that_fills_during_the_sales_is_sold_too(self):
        class Late(Broker):
            async def call_tool(self, tool, args):
                out = await super().call_tool(tool, args)
                if tool == 'close_position' and self.calls.count('close_position') == 1:
                    self.positions.append(pos('BTCUSD', 1, 100, 100))           # the same coin again
                return out
        b = Late(positions=[pos('BTCUSD', 2, 100, 100)], prices={'BTC/USD': 100})
        out = self.flat(b); self.assertEqual((len(out['sold']), b.positions, out['complete']), (2, [], True))

    def test_an_order_that_will_not_cancel_is_not_complete(self):
        b = Flaky(lambda t, n, b: t.startswith('cancel')); b.stops = [self.order()]
        out = self.flat(b); self.assertFalse(out['complete']); self.assertIn('still open', out['failed'][0])

    def test_its_own_unfinished_sale_is_not_cancelled(self):
        class Slow(Broker):
            async def call_tool(self, tool, args):
                out = await super().call_tool(tool, args)
                if tool == 'close_position':
                    self.stops.append({'id': 'close-BTC/USD', 'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market'})
                return out
        b = Slow(positions=[pos('BTCUSD', 1, 100, 100)], never_fill={'BTC/USD'})
        out = self.flat(b, fill_timeout=0)
        self.assertEqual(([o['id'] for o in b.stops], out['complete'], b.calls.count('close_position')), (['close-BTC/USD'], False, 1))

    def test_unreadable_positions_are_not_complete(self):
        self.assertFalse(self.flat(Flaky(lambda t, n, b: t == 'get_all_positions'))['complete'])


class PauseAfterFlatten(Case):
    WANT = {'ETH/USD': ('UNCLEAR',)}

    def test_the_agent_does_not_buy_back_until_resumed(self):
        self.broker = b = Broker(positions=[pos('BTCUSD', 1, 100, 100)], prices={'BTC/USD': 100})
        out = run(flatten.execute(ACCT, fee_wait=0)); self.assertTrue(out['complete'] and out['paused'])
        self.assertLess(b.calls.index('create_watchlist'), b.calls.index('close_position'))     # paused before selling
        r = self.go(b, self.WANT); self.assertEqual(b.buys, []); self.assertIn('PAUSED', r['summary'])
        run(flatten.set_paused(ACCT, False))
        self.assertEqual(self.go(b, self.WANT)['new_trades'], 1)

    def test_a_pause_does_not_stop_sells_or_stops(self):
        b = Broker(positions=[TS.held('BTCUSD', -.2), TS.held('ETHUSD')], prices={'BTCUSD': 80})
        b.watchlists = [{'id': 'w', 'name': M.PAUSE_LIST}, {'id': 'mine', 'name': 'Tech'}]
        r = self.go(b); self.assertIn('SOLD BTC/USD', r['summary']); self.assertEqual([o['symbol'] for o in b.stops], ['ETH/USD'])
        self.broker = b; run(flatten.set_paused(ACCT, False)); self.assertEqual([w['name'] for w in b.watchlists], ['Tech'])

    def test_a_pause_set_during_a_run_stops_the_next_buy(self):
        class PausedAfterOne(Broker):
            async def call_tool(self, tool, args):
                out = await super().call_tool(tool, args)
                if tool == 'place_crypto_order' and args['side'] == 'buy':
                    self.watchlists = [{'id': 'w', 'name': M.PAUSE_LIST}]
                return out
        b = PausedAfterOne(); r = self.go(b, {p: ('UNCLEAR',) for p in TS.COINS}); self.assertEqual((len(b.buys), r['new_trades']), (1, 1))

    def test_an_unreadable_flag_means_no_buys(self):
        b = Flaky(lambda t, n, b: t == 'get_watchlists')
        r = self.go(b, self.WANT); self.assertEqual(b.buys, []); self.assertIn('pause', r['summary'])

    def test_a_failed_pause_is_reported_and_everything_is_still_sold(self):
        self.broker = Flaky(lambda t, n, b: t == 'create_watchlist', positions=[pos('BTCUSD', 1, 100, 100)], prices={'BTC/USD': 100})
        out = run(flatten.execute(ACCT, fee_wait=0)); self.assertEqual((out['complete'], out['paused']), (True, False))
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            flatten._print_execute(out)
        self.assertIn('NOT PAUSED', text.getvalue())


class DamagedWithdrawalFile(Case):
    """cashout_state.json holds what was put in and withdrawn. Damaged must never look like "nothing withdrawn"."""
    HALF = '{"B": {"contributed": 100000.0, "withdrawn": 50'

    def damage(self, text=HALF):
        with open(capital.STATE_PATH, 'w') as f:
            f.write(text)

    def test_a_damaged_file_is_an_error(self):
        for text in (self.HALF, '', '[]', '{"B": 5}', '{"B": {"withdrawn": "x"}}', '{"B": {"withdrawn": NaN}}', '{"B": {"withdrawn": -5}}'):
            with self.subTest(text):
                self.damage(text)
                with self.assertRaisesRegex(RuntimeError, 'cashout_state.json'):
                    capital.withdrawn('B')

    def test_a_missing_file_still_means_nothing_recorded(self):
        self.assertEqual((capital.withdrawn('B'), capital.recorded('B')), (0, False))

    def test_a_withdrawal_never_overwrites_a_damaged_file(self):
        self.damage(); self.broker = Broker()
        with self.assertRaises(RuntimeError):
            run(cashout.execute(ACCT, 10))
        with self.assertRaises(RuntimeError):
            capital.record_withdrawal('B', amount=10, sold=False, realized_gain=0, tax_rate=0, est_tax=0, after_tax=10, equity_before=100)
        with open(capital.STATE_PATH) as f:
            self.assertEqual(f.read(), self.HALF)
        self.assertEqual(capital.ledger('B'), [])

    def test_a_crash_while_saving_keeps_the_old_file(self):
        capital.save_state({'B': {'withdrawn': 5000.0}})

        def crash(state, f, **kw):
            f.write('{"B": {"with'); raise OSError('disk full')
        with mock.patch('capital.json.dump', crash), self.assertRaises(OSError):
            capital.save_state({'B': {'withdrawn': 6000.0}})
        self.assertEqual(capital.withdrawn('B'), 5000)

    def test_the_agent_still_sells_and_reports_but_buys_nothing(self):
        for a, kw in ((None, {}), (C, ALL_ON)):
            with self.subTest(a and a.name), env(**kw):
                self.damage()
                b = Broker(positions=[TS.held('BTCUSD', -.2), TS.held('ETHUSD')], prices={'BTCUSD': 80}, number='9' if kw else 'PA1')
                r = self.go(b, {'LINK/USD': ('UNCLEAR',)}, a=a)
                self.assertEqual((r['exits'], b.buys, [o['symbol'] for o in b.stops]), (1, [], ['ETH/USD']))
                self.assertIn('SOLD BTC/USD', r['summary']); self.assertIn('cashout_state.json', r['summary'])
                self.assertTrue(any('Sold' in m and 'cashout_state.json' in m for m in self.sent), self.sent)


class ProfitAfterWithdrawal(Base):
    """$1,000 put in. The fake account's equity is $1,000."""
    def facts(self, a, real=False, **state):
        capital.save_state({a.name: {'contributed': 1000.0, **state}})
        with env(**(ALL_ON if real else {})):
            return run(cashout.facts(a))

    def test_a_withdrawal_is_not_a_loss(self):
        f = self.facts(ACCT, withdrawn=50.0)
        self.assertEqual((f['profit'], f['realized_est'], f['true_return_pct'], f['working_equity']), (0, 0, 0, 950))

    def test_real_money_counts_what_you_took_out(self):
        f = self.facts(C, real=True, withdrawn=50.0)                            # $1,000 left and $50 taken out
        self.assertEqual((f['profit'], f['working_equity']), (50, 1000)); self.assertAlmostEqual(f['true_return_pct'], 5)

    def test_the_all_profit_button_leaves_out_profit_already_withdrawn(self):
        with open(os.path.join(os.path.dirname(flatten.__file__), 'templates', 'dashboard.html')) as f:
            self.assertIn('Math.max(0,f.profit-f.withdrawn)', f.read())


class DashboardStart(Base):
    def test_b_is_measured_from_its_own_starting_amount_like_discord(self):
        import dashboard
        capital.save_state({'B': {'contributed': 800.0, 'withdrawn': 0.0}})     # the fake account's equity is $1,000

        @contextlib.asynccontextmanager
        async def session(_=None):
            yield self.broker
        with mock.patch.object(dashboard, 'mcp_session', session):
            b, _ = run(dashboard._fetch_b())
        self.assertEqual((b['start'], b['pl'], b['pl_pct'], b['true_return_pct']), (800, 200, 25, 25))


class CompareStart(Base):
    def test_b_and_its_history_are_measured_from_its_own_start(self):
        import compare
        capital.save_state({'B': {'contributed': 800.0}, 'A': {'contributed': 1250.0}})     # both fake accounts hold $1,000
        os.mkdir(os.path.join(self.tmp.name, 'research'))
        rows = 'date,equity,total_pct,closed_trades,open_positions\n2026-09-12,900,-0.56,4,4\n2026-12-28,1200,-0.34,33,1\n'
        with open(os.path.join(self.tmp.name, 'research', 'stats_history-B.csv'), 'w') as f:
            f.write(rows)

        @contextlib.asynccontextmanager
        async def session(_=None):
            yield self.broker
        text = io.StringIO()
        with mock.patch.object(compare, 'mcp_session', session), mock.patch.object(compare, '__file__', os.path.join(self.tmp.name, 'x.py')), \
                contextlib.redirect_stdout(text):
            run(compare.main())
        out = text.getvalue()
        self.assertRegex(out, r'measured from +\$1,250 +\$800'); self.assertRegex(out, r'total return +-20.00% +\+25.00%')
        self.assertRegex(out, r'2026-12-28 +\$1,200 +\+50.00%')
        self.assertNotIn('2026-09-12', out)                                     # before B's starting amount was set


def stop(sym, qty, **kw):
    return {'id': f'{sym}{qty}', 'symbol': sym, 'side': 'sell', 'type': 'stop_limit', 'qty': str(qty), **kw}


class NoStops(Broker):
    """Refuses every stop order."""
    async def call_tool(self, tool, args):
        if tool == 'place_crypto_order' and args['side'] == 'sell':
            return self._err('HTTP error 403: stop refused')
        return await super().call_tool(tool, args)


class HonestReports(Case):
    """The journal and Discord must say when a sale or a stop didn't happen, even if nothing else did."""
    def setUp(self):
        super().setUp()
        p = mock.patch('instruments.base.FILL_WAIT', 0); p.start(); self.addCleanup(p.stop)

    def told(self, r, *words):
        for where in (r['summary'], ' '.join(self.sent)):
            for w in words:
                self.assertIn(w, where)

    def test_a_refused_coin_sale_is_reported(self):
        b = Broker(positions=[TS.held('BTCUSD', -.2)], refuse={'BTCUSD'})
        r = self.go(b); self.told(r, 'BTCUSD', 'NOT sold'); self.assertEqual(r['exits'], 0); self.assertNotIn('SOLD BTC', r['summary'])
        self.assertEqual([o['qty'] for o in b.stops], ['10.000000000'])         # protected again

    def test_a_refused_option_sale_is_reported(self):
        sym = 'SPY270122P00730000'
        r, _ = self.options(Broker(positions=[option(sym, plpc=-.9)], refuse={sym}), ())
        self.told(r, sym, 'NOT sold'); self.assertEqual((r['exits'], r['open_positions']), (0, 1))

    def test_a_coin_without_a_stop_is_reported(self):
        self.told(self.go(NoStops(positions=[TS.held('BTCUSD')])), 'BTCUSD', 'NO STOP')
        self.told(self.go(NoStops(), {'ETH/USD': ('UNCLEAR',)}), 'ETH/USD', 'NO STOP', 'UNCLEAR')     # right after a buy
        self.told(self.go(Broker(positions=[{**TS.held('BTCUSD'), 'qty_available': '0'}])), 'BTCUSD', 'NO STOP')

    def test_a_sale_is_only_sold_once_it_fills(self):
        r = self.go(Broker(positions=[TS.held('BTCUSD', -.2)], never_fill={'BTCUSD'}))
        self.told(r, 'BTCUSD', 'NOT confirmed'); self.assertNotIn('SOLD BTC', r['summary']); self.assertEqual((r['exits'], r['open_positions']), (0, 1))
        sym = 'SPY270122P00730000'
        r, _ = self.options(Broker(positions=[option(sym, plpc=-.9)], never_fill={sym}), ())
        self.told(r, sym, 'NOT confirmed'); self.assertEqual(r['exits'], 0)

    def test_nothing_wrong_and_nothing_done_sends_no_message(self):
        b = Broker(positions=[TS.held('BTCUSD')]); b.stops = [stop('BTC/USD', 10)]
        alarms = lambda: [m for m in self.sent if 'market type' not in m]
        self.go(b); self.assertEqual(alarms(), [])
        b.watchlists = [{'id': 'w', 'name': M.PAUSE_LIST}]                      # a pause you chose is not a problem
        self.assertIn('PAUSED', self.go(b)['summary']); self.assertEqual(alarms(), [])

    def test_a_sold_coin_still_in_the_list_gets_no_stop_and_no_alarm(self):
        class Lagging(Broker):
            async def call_tool(self, tool, args):
                before = list(self.positions); out = await super().call_tool(tool, args)
                if tool == 'close_position':
                    self.positions = before                                     # Alpaca's list has not caught up
                return out
        b = Lagging(positions=[TS.held('BTCUSD', -.2)], prices={'BTCUSD': 80})
        r = self.go(b); self.assertIn('SOLD BTC/USD', r['summary']); self.assertEqual(b.stops, []); self.assertNotIn('⚠️', r['summary'])


class WholeCoinProtected(Case):
    def qty(self, position, stops):
        b = Broker(positions=[position]); b.stops = list(stops); self.go(b)
        return [float(o['qty']) for o in b.stops]

    def test_the_uncovered_part_gets_its_own_stop(self):
        self.assertEqual(self.qty({**TS.held('BTCUSD'), 'qty_available': '6'}, [stop('BTC/USD', 4)]), [4, 6])

    def test_a_partly_used_stop_covers_only_what_is_left_of_it(self):
        self.assertEqual(self.qty({**TS.held('BTCUSD'), 'qty_available': '3'}, [stop('BTC/USD', 10, filled_qty='3')]), [10, 3])

    def test_a_covered_coin_is_left_alone(self):
        self.assertEqual(self.qty({**TS.held('BTCUSD'), 'qty_available': '0'}, [stop('BTC/USD', 10)]), [10])
        self.assertEqual(self.qty({**TS.held('BTCUSD'), 'qty_available': '0.001'}, [stop('BTC/USD', 9.999)]), [9.999])  # a speck

    def test_a_part_that_cannot_get_a_stop_yet_is_reported(self):
        b = Broker(positions=[{**TS.held('BTCUSD'), 'qty_available': '2'}]); b.stops = [stop('BTC/USD', 4)]
        r = self.go(b); self.assertEqual([float(o['qty']) for o in b.stops], [4, 2]); self.assertIn('NO STOP on 4 of 10', r['summary'])

    def test_a_coin_already_being_sold_needs_no_stop(self):
        b = Broker(positions=[{**TS.held('BTCUSD'), 'qty_available': '0'}]); b.stops = [stop('BTC/USD', 10, type='market')]
        r = self.go(b); self.assertEqual(len(b.stops), 1); self.assertNotIn('NO STOP', r['summary'])

    def test_a_buy_that_fills_in_pieces_is_fully_covered(self):
        class Pieces(Broker):
            async def call_tool(self, tool, args):
                out = await super().call_tool(tool, args)
                if tool == 'place_crypto_order' and args['side'] == 'buy':
                    self.full = args['qty']; self.looks = 0
                if tool == 'get_all_positions' and getattr(self, 'full', None):
                    self.looks += 1; q = '4' if self.looks < 3 else self.full
                    return self._ok({'result': [{**self.positions[0], 'qty': q, 'qty_available': q}]})
                return out
        b = Pieces(); self.go(b, {'ETH/USD': ('UNCLEAR',)})
        self.assertEqual([round(float(o['qty']), 4) for o in b.stops], [round(float(b.full), 4)])


class FlattenOldList(Case):
    class Old(Broker):
        """Keeps listing a sold coin for a few more looks, and refuses to sell it again."""
        looks = 4

        async def call_tool(self, tool, args):
            if tool == 'close_position' and self.calls.count('close_position'):
                self.calls.append(tool)
                return self._err('HTTP error 404: position does not exist')
            before = list(self.positions); out = await super().call_tool(tool, args)
            if tool == 'close_position':
                self.old = before
            if tool == 'get_all_positions' and getattr(self, 'old', None) and self.looks:
                self.looks -= 1
                return self._ok({'result': self.old})
            return out

    def test_a_sold_coin_still_in_the_list_is_not_a_failure(self):
        self.broker = self.Old(positions=[pos('BTCUSD', 1, 100, 100)], prices={'BTC/USD': 100})
        out = run(flatten.execute(ACCT, fee_wait=0))
        self.assertEqual((out['complete'], out['failed'], len(out['sold'])), (True, [], 1))

    def test_a_coin_that_really_is_still_held_is_a_failure(self):
        self.broker = self.Old(positions=[pos('BTCUSD', 1, 100, 100)], prices={'BTC/USD': 100}); self.broker.looks = 999
        out = run(flatten.execute(ACCT, fee_wait=0)); self.assertFalse(out['complete']); self.assertIn('BTCUSD', out['failed'][0])


class HarvestGate(Base):
    """The fake account has $1,000 equity and $100 cash."""
    def setUp(self):
        super().setUp()
        LG.record_deposit('B', 100)
        for p in (mock.patch.object(harvest.C, 'HARVEST_FLOOR', 0), mock.patch('destinations._DIR', self.tmp.name)):
            p.start(); self.addCleanup(p.stop)

    def max_safe(self, a=ACCT, **kw):
        with env(**kw):
            return run(harvest.gate(a, 0))['max_safe_harvest']

    def test_money_already_withdrawn_cannot_be_approved_again(self):
        self.assertEqual(self.max_safe(), 100)
        run(cashout.execute(ACCT, 60)); self.assertEqual(self.max_safe(), 40)
        run(cashout.execute(ACCT, 40)); self.assertEqual(self.max_safe(), 0)

    def test_real_money_that_left_is_not_subtracted_twice(self):
        capital.save_state({'C': {'withdrawn': 60.0}}); LG.record_deposit('C', 100)
        self.assertEqual(self.max_safe(C, **ALL_ON), 100)
        self.assertEqual(self.max_safe(C), 40)                                  # C rehearsing on paper

    def test_a_recorded_plan_keeps_the_real_equity(self):
        capital.save_state({'B': {'withdrawn': 60.0}}); destinations.register('B', 'bank', 'bank')
        self.assertEqual(run(destinations.plan_live(ACCT, 10))['equity_before'], 1000)

    def gains(self):
        """$100 of profit in each of 2025 and 2026: about $30 of estimated tax each."""
        for y in (2025, 2026):
            self.broker.fills += [fill(f'b{y}', 'buy', 1, 100, f'{y}-03-01T15:00:00Z'), fill(f's{y}', 'sell', 1, 200, f'{y}-04-01T15:00:00Z')]

    def on(self, year):
        return mock.patch('ledger._now_et', return_value=dt.datetime(year, 1, 1, 9, tzinfo=LG._ET))

    def test_last_years_tax_stays_reserved_until_recorded_as_paid(self):
        self.gains()
        with self.on(2027):
            self.assertEqual(self.max_safe(), 40)
            LG.record_tax_paid('B', 2025, 30); self.assertEqual(self.max_safe(), 70)
            LG.record_tax_paid('B', 2026, 10); self.assertEqual(self.max_safe(), 80)

    def test_paying_too_much_for_one_year_does_not_cover_another(self):
        self.gains()
        with self.on(2026):
            LG.record_tax_paid('B', 2025, 500); self.assertEqual(LG.unpaid_tax('B') if self.max_safe() else None, 30)

    def test_bad_tax_payments_are_refused(self):
        for year, amount in ((2026, 0), (2026, -5), (2026, float('nan')), (26, 100), (2999, 100)):
            with self.subTest(year=year, amount=amount), self.assertRaises(ValueError):
                LG.record_tax_paid('B', year, amount)

    def test_command_line(self):
        out = io.StringIO()
        with mock.patch.object(sys, 'argv', ['harvest.py', 'b', 'paid', '2026', '12.50']), contextlib.redirect_stdout(out):
            harvest.main()
        self.assertEqual(LG.tax_paid('B', 2026), 12.5); self.assertIn('12.50', out.getvalue()); self.assertEqual(self.broker.calls, [])


if __name__ == '__main__':
    unittest.main()
