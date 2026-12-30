"""Tests for the tax ledger and the sell paths. A fake broker stands in for Alpaca: no network,
no keys, no trades, and all files go to a temp folder.

Run:  .venv/bin/python -m unittest discover -s tests
"""
import asyncio, contextlib, io, json, os, subprocess, sys, tempfile, unittest
from types import SimpleNamespace as NS
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import accounts, capital, cashout, config, destinations, fills, flatten, harvest, ledger as LG, mcp_client as M, report
from instruments.crypto import CryptoSpotHandler
from risk import RiskManager

ACCT = accounts.Account(name='B', api_key='k', secret_key='s', asset_classes=('crypto',))
run = asyncio.run


def fill(oid, side, qty, price, t, sym='BTC/USD', n=0):
    return {'id': f'{oid}-{n}', 'order_id': oid, 'side': side, 'qty': str(qty), 'price': str(price),
            'transaction_time': t, 'symbol': sym}


def coin_fee(qty, t, sym='BTCUSD'):
    return {'id': f'cf{t}{qty}', 'symbol': sym, 'qty': str(-qty), 'net_amount': '0', 'created_at': t,
            'status': 'executed'}


def usd_fee(amount, t):
    return {'id': f'uf{t}{amount}', 'net_amount': str(-amount), 'created_at': t, 'status': 'executed'}


class FakeBroker:
    """Speaks the same reply format as Alpaca's MCP server, including both kinds of refusal."""
    def __init__(self, positions=(), fills=(), fees=(), number='PA123', refuse=(), never_fill=(),
                 prices=None, activity_error=False):
        self.positions, self.fills, self.fees = list(positions), list(fills), list(fees)
        self.number, self.refuse, self.never_fill = number, set(refuse), set(never_fill)
        self.prices, self.activity_error = prices or {}, activity_error
        self.calls, self.orders, self.watchlists = [], {}, []

    def _ok(self, data):
        return NS(isError=False, content=[NS(text=json.dumps({'_alpaca_mcp_security': {}, 'data': data}))])

    def _err(self, text):
        return NS(isError=True, content=[NS(text=text)])

    async def call_tool(self, tool, args):
        self.calls.append(tool)
        if tool == 'get_account_info':
            return self._ok({'account_number': self.number, 'equity': '1000', 'cash': '100'})
        if tool == 'get_all_positions':
            return self._ok({'result': self.positions})
        if tool == 'get_watchlists':
            return self._ok({'result': self.watchlists})
        if tool == 'create_watchlist':
            self.watchlists.append({'id': f'w{len(self.watchlists)}', 'name': args['name']})
            return self._ok(self.watchlists[-1])
        if tool == 'delete_watchlist_by_id':
            self.watchlists = [w for w in self.watchlists if w['id'] != args['watchlist_id']]
            return self._ok({})
        if tool == 'get_account_activities':
            if self.activity_error:
                return self._err('HTTP error 500: Internal')
            rows = self.fills if args['activity_types'] == ['FILL'] else self.fees
            ids = [r['id'] for r in rows]
            i = ids.index(args['page_token']) + 1 if args.get('page_token') else 0
            return self._ok({'result': rows[i:i + args['page_size']]})
        if tool == 'close_position':
            sym = args['symbol_or_asset_id']
            if sym in self.refuse:
                return self._err("HTTP error 403: Forbidden - {'message': 'insufficient balance'}")
            oid = f'close-{sym}'
            p = next(p for p in self.positions if M._norm(p['symbol']) == M._norm(sym))
            self.orders[oid] = {'id': oid, 'status': 'accepted', 'filled_qty': '0'}
            if sym not in self.never_fill:
                px = self.prices[sym]
                self.orders[oid] = {'id': oid, 'status': 'filled', 'filled_qty': p['qty'],
                                    'filled_avg_price': str(px)}
                self.fills.append(fill(oid, 'sell', p['qty'], px, '2026-06-01T15:00:00Z', sym))
                self.fees.append(usd_fee(0.0025 * float(p['qty']) * px, '2026-06-01T15:00:02Z'))
                self.positions.remove(p)
            return self._ok({'id': oid, 'status': 'accepted'})
        if tool == 'get_order_by_id':
            return self._ok(self.orders[args['order_id']])
        if tool == 'place_crypto_order':
            return self._ok({'error': {'message': 'API rejected the order', 'http_status': 403}})
        return self._ok({'result': []})


def pos(sym, qty, price, entry):
    return {'symbol': sym, 'asset_class': 'crypto', 'qty': str(qty), 'qty_available': str(qty),
            'market_value': str(qty * price), 'unrealized_pl': str(qty * (price - entry)),
            'avg_entry_price': str(entry)}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.broker = FakeBroker()

        @contextlib.asynccontextmanager
        async def session(acct=None):
            yield self.broker

        async def no_sleep(_):
            return None
        for target, value in (('ledger._DIR', self.tmp.name), ('report._DIR', self.tmp.name),
                              ('capital._DIR', self.tmp.name), ('journal._DIR', self.tmp.name),
                              ('capital.STATE_PATH', os.path.join(self.tmp.name, 'state.json')),
                              ('flatten.mcp_session', session), ('cashout.mcp_session', session),
                              ('fills.mcp_session', session), ('mcp_client.asyncio.sleep', no_sleep)):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    def book(self, fl, fe=()):
        LG.rebuild('B', fills.to_events(fl, list(fe))['events'])
        return LG.disposals('B')


class LedgerMath(Base):
    def test_uses_real_purchase_and_sale_prices_net_of_fees(self):
        rows = self.book([fill('b', 'buy', 1, 100, '2026-01-01T15:00:00Z'),
                          fill('s', 'sell', 0.99, 150, '2026-02-01T15:00:00Z')],
                         [coin_fee(0.01, '2026-01-01T15:00:02Z'), usd_fee(0.50, '2026-02-01T15:00:02Z')])
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['cost_basis'], rows[0]['proceeds'], rows[0]['gain_loss']),
                         ('100.0', '148.0', '48.0'))
        self.assertEqual(LG.open_lots('B'), [])

    def test_running_twice_does_not_double_count(self):
        fl = [fill('b', 'buy', 2, 100, '2026-01-01T15:00:00Z'), fill('s', 'sell', 1, 90, '2026-01-02T15:00:00Z')]
        self.assertEqual(self.book(fl), self.book(fl))

    def test_fifo_order_and_slices_of_one_order_merge(self):
        rows = self.book([fill('b1', 'buy', 1, 100, '2026-01-01T15:00:00Z'),
                          fill('b2', 'buy', 1, 200, '2026-01-05T15:00:00Z'),
                          fill('s', 'sell', 0.5, 300, '2026-01-06T15:00:00Z', n=1),
                          fill('s', 'sell', 1.0, 300, '2026-01-06T15:00:01Z', n=2)])
        self.assertEqual([(r['acquired'], r['cost_basis']) for r in rows],
                         [('2026-01-01', '100.0'), ('2026-01-05', '100.0')])

    def test_long_term_starts_the_day_after_the_anniversary(self):
        import datetime as dt
        d = dt.date
        self.assertEqual(LG._term(d(2027, 3, 1), d(2028, 3, 1)), 'short')     # 366 days, still 1 year
        self.assertEqual(LG._term(d(2027, 3, 1), d(2028, 3, 2)), 'long')
        self.assertEqual(LG._term(d(2028, 2, 29), d(2029, 2, 28)), 'short')

    def test_coins_with_no_purchase_are_flagged_not_guessed(self):
        rows = self.book([fill('s', 'sell', 1, 90, '2026-01-02T15:00:00Z')])
        self.assertEqual(rows[0]['acquired'], 'UNKNOWN')
        self.assertIn('BASIS UNKNOWN', rows[0]['note'])

    def test_fee_total_is_exact_even_when_batches_are_uneven(self):
        ev = fills.to_events([fill('a', 'sell', 1, 100, '2026-01-01T15:00:00Z'),
                              fill('b', 'sell', 3, 100, '2026-01-01T15:00:01Z')],
                             [usd_fee(0.8, '2026-01-01T15:00:03Z'), usd_fee(0.2, '2026-01-01T15:00:09Z')])
        self.assertAlmostEqual(sum(e['amount'] for e in ev['events']), 399.0)
        self.assertEqual(ev['fees_pending'], 0)

    def test_options_are_reported_as_left_out(self):
        self.broker = FakeBroker(fills=[fill('o', 'buy', 1, 5, '2026-01-01T15:00:00Z', 'SPY261106C00773000')])
        self.assertIn('NOT included', ' '.join(fills.notes(run(fills.sync(ACCT)), 2026)))

    def test_coins_moved_out_are_not_called_a_sale(self):
        self.broker = FakeBroker(fills=[fill('b', 'buy', 1, 100, '2026-01-01T15:00:00Z')])
        r = run(fills.sync(ACCT))
        self.assertEqual(LG.disposals('B'), [])
        self.assertIn('NOT logged as a sale', r['warnings'][0])

    def test_reads_every_page(self):
        self.broker = FakeBroker(fills=[fill(f'b{i}', 'buy', 1, 1, '2026-01-01T15:00:00Z') for i in range(250)])
        self.assertEqual(run(fills.sync(ACCT))['fills'], 250)

    def test_failed_read_raises_and_leaves_ledger_alone(self):
        self.book([fill('b', 'buy', 1, 100, '2026-01-01T15:00:00Z')])
        self.broker = FakeBroker(activity_error=True)
        with self.assertRaises(M.BrokerError):
            run(fills.sync(ACCT))
        self.assertEqual(len(LG.open_lots('B')), 1)

    def test_report_carries_the_warnings(self):
        self.book([fill('b', 'buy', 1, 100, '2026-01-01T15:00:00Z'), fill('s', 'sell', 1, 150, '2026-01-02T15:00:00Z')])
        with open(report.write_csv('B', 2026, notes=['61 option fills NOT included'])) as f:
            text = f.read()
        self.assertIn('61 option fills NOT included', text)
        self.assertIn('50.00', text)


BUYS = [fill('b1', 'buy', 1, 100, '2026-01-01T15:00:00Z', 'BTC/USD'),
        fill('b2', 'buy', 2, 50, '2026-01-01T15:00:00Z', 'ETH/USD')]
FEES = [coin_fee(0.0, '2026-01-01T15:00:02Z')]


class Flatten(Base):
    def broker_with(self, **kw):
        self.broker = FakeBroker(positions=[pos('BTCUSD', 1, 150, 100), pos('ETHUSD', 2, 40, 50)],
                                 fills=BUYS, prices={'BTC/USD': 151, 'ETH/USD': 39}, **kw)

    def test_books_the_real_fill_not_the_quoted_price(self):
        self.broker_with()
        out = run(flatten.execute(ACCT, fee_wait=0))
        self.assertTrue(out['complete'])
        rows = {r['asset']: r for r in LG.disposals('B')}
        self.assertAlmostEqual(float(rows['BTCUSD']['gain_loss']), 151 * 0.9975 - 100, delta=0.006)
        self.assertAlmostEqual(float(rows['ETHUSD']['gain_loss']), 78 * 0.9975 - 100, delta=0.006)
        self.assertEqual({r['kind'] for r in rows.values()}, {'flatten'})

    def test_refused_sale_is_never_booked_and_the_rest_still_sell(self):
        self.broker_with(refuse=['BTC/USD'])
        out = run(flatten.execute(ACCT, fee_wait=0))
        self.assertFalse(out['complete'])
        self.assertIn('BTCUSD NOT sold', out['failed'][0])
        self.assertEqual([r['asset'] for r in LG.disposals('B')], ['ETHUSD'])

    def test_accepted_but_unfilled_is_not_a_sale(self):
        self.broker_with(never_fill=['BTC/USD'])
        out = run(flatten.execute(ACCT, fill_timeout=0, fee_wait=0))
        self.assertIn('NOT confirmed', out['failed'][0])
        self.assertEqual([r['asset'] for r in LG.disposals('B')], ['ETHUSD'])

    def test_refuses_a_live_account(self):
        self.broker_with(number='912345678')
        with self.assertRaisesRegex(RuntimeError, 'PAPER'):
            run(flatten.execute(ACCT))
        self.assertNotIn('close_position', self.broker.calls)
        self.assertNotIn('cancel_all_orders', self.broker.calls)

    def test_reconcile_after_alpacas_own_close_all(self):
        self.broker = FakeBroker(fills=BUYS[:1] + [fill('ui', 'sell', 1, 130, '2026-03-01T15:00:00Z')])
        run(fills.sync(ACCT))
        self.assertEqual(LG.disposals('B')[0]['gain_loss'], '30.0')

    def test_ledger_failure_after_selling_is_loud(self):
        self.broker_with(activity_error=True)
        out = run(flatten.execute(ACCT, fee_wait=0))
        self.assertEqual(len(out['sold']), 2)
        self.assertIn('NOT updated', out['ledger_error'])
        with contextlib.redirect_stdout(io.StringIO()) as s:
            flatten._print_execute(out)
        self.assertIn('NOT updated', s.getvalue())

    def test_preview_uses_real_lots_and_trades_nothing(self):
        self.broker_with()
        p = run(flatten.preview(ACCT))
        self.assertEqual(p['realized_gain'], 30.0)                 # +50 BTC, −20 ETH
        self.assertEqual(p['est_tax_this_action'], 9.0)
        self.assertNotIn('close_position', self.broker.calls)


class Cashout(Base):
    def test_refused_sale_records_no_withdrawal(self):
        self.broker = FakeBroker(positions=[pos('BTCUSD', 1, 900, 800)], refuse=['BTC/USD'])
        out = run(cashout.execute(ACCT, 500))
        self.assertIn('NOT recorded', out['exec_error'])
        self.assertEqual(capital.withdrawn('B'), 0.0)

    def test_filled_sale_records_the_withdrawal(self):
        self.broker = FakeBroker(positions=[pos('BTCUSD', 1, 900, 800)], prices={'BTC/USD': 900})
        self.assertTrue(run(cashout.execute(ACCT, 500))['executed'])
        self.assertEqual(capital.withdrawn('B'), 500.0)

    def test_refuses_a_live_account(self):
        self.broker = FakeBroker(number='912345678')
        with self.assertRaisesRegex(RuntimeError, 'PAPER'):
            run(cashout.execute(ACCT, 50))
        self.assertEqual(capital.withdrawn('B'), 0.0)


class Safety(Base):
    def test_both_kinds_of_refusal_raise(self):
        with self.assertRaises(M.BrokerError) as c:
            run(M.buy_crypto(self.broker, 'BTC/USD', 1, 'rg-MOMENTUM-X-20260101T000000'))
        self.assertFalse(c.exception.maybe_sent)
        self.broker.refuse = {'BTC/USD'}
        with self.assertRaises(M.BrokerError):
            run(M.close_option(self.broker, 'BTC/USD'))

    def test_agent_does_not_claim_a_refused_buy(self):
        rm = RiskManager(equity=1000, day_start_equity=1000, open_positions=0)
        with contextlib.redirect_stdout(io.StringIO()):
            label = run(CryptoSpotHandler().scan_and_enter(self.broker, 'BTC/USD', {'direction': 'bull'}, 100, rm))
        self.assertIsNone(label)
        self.assertEqual(rm.open_positions, 0)

    def test_agent_survives_a_refused_close(self):
        p = {**pos('BTCUSD', 1, 150, 100), 'unrealized_plpc': '0.5'}
        self.broker = FakeBroker(positions=[p], refuse=['BTCUSD'])
        rm = NS(open_positions=1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run(CryptoSpotHandler().manage_exits(self.broker, [p], rm)), 0)
        self.assertEqual(rm.open_positions, 1)

    def test_account_names(self):
        self.assertEqual(accounts.get_account('b').name, 'B')
        with self.assertRaises(SystemExit):
            accounts.get_account('z')

    def test_harvest_lowercase_b_reads_account_b(self):
        seen = []

        async def gate(acct, amount, year=None):
            seen.append(acct.name)
            return harvest.evaluate(amount, equity=1, basis=1, free_cash=1)
        with mock.patch('harvest.gate', gate), mock.patch.object(sys, 'argv', ['harvest.py', 'b']), \
                contextlib.redirect_stdout(io.StringIO()):
            harvest.main()
        self.assertEqual(seen, ['B'])

    def test_missing_b_keys_never_become_a_keys(self):
        # Blank values (not absent ones) so a local .env can't fill them back in.
        env = {**os.environ, 'ALPACA_API_KEY': 'aaa', 'ALPACA_SECRET_KEY': 'aaa',
               'ALPACA_B_API_KEY': '', 'ALPACA_B_SECRET_KEY': ''}
        code = ('import accounts as a\nassert a.ACCOUNT_B.api_key == ""\n'
                'try: a.require_keys(a.ACCOUNT_B)\nexcept RuntimeError as e: print(e)')
        out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertIn('ALPACA_B_API_KEY', out.stdout, out.stderr)

    def test_b_with_a_keys_is_refused(self):
        same = accounts.Account(name='B', api_key='x', secret_key='y')
        with mock.patch('accounts.ACCOUNT_A', accounts.Account(name='A', api_key='x', secret_key='y')):
            with self.assertRaises(RuntimeError):
                accounts.require_keys(same)

    def test_b_trades_only_wallet_withdrawable_coins(self):
        self.assertEqual(accounts.ACCOUNT_B.crypto_universe, ('BTC/USD', 'ETH/USD', 'PAXG/USD', 'LINK/USD'))
        self.assertEqual({c.split('/')[0] for c in config.CRYPTO_UNIVERSE}, set(config.HARVEST_WALLET_COINS))
        self.assertEqual(config.CRYPTO_UNIVERSE, list(accounts.ACCOUNT_B.crypto_universe))

    def test_paxg_and_link_can_go_to_a_wallet_but_sol_and_ltc_cannot(self):
        with mock.patch('destinations._DIR', self.tmp.name):
            for coin in ('PAXG', 'LINK'):
                self.assertEqual(destinations.register('B', coin, 'wallet', coin)['coin'], coin)
            for coin in ('SOL', 'LTC'):
                with self.assertRaises(ValueError):
                    destinations.register('B', coin, 'wallet', coin)

    def test_tax_files_are_git_ignored(self):
        names = [f'{n}-C.csv' for n in ('deposits', 'lots', 'disposals', 'harvests', 'order-kinds', 'taxpaid')]
        names += ['destinations-C.json', 'form8949-C-2026.csv']
        out = subprocess.run(['git', 'check-ignore', *names], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(out.stdout.split(), names)


if __name__ == '__main__':
    unittest.main()
