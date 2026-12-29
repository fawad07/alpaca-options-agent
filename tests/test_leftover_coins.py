"""A speck of a coin left after a sale must never count as "already holding it".
Fake broker only: no network, no trades, no Discord."""
import asyncio, contextlib, io, os, sys, unittest
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_tax_ledger import Base, FakeBroker, pos
import accounts, agent
from instruments.crypto import CryptoSpotHandler, _sell_qty

COINS = ('BTC/USD', 'ETH/USD', 'PAXG/USD', 'LINK/USD')
ACCT = accounts.Account(name='B', api_key='k', secret_key='s', asset_classes=('crypto',),
                        max_concurrent=6, crypto_universe=COINS)


class Market(FakeBroker):
    """Fills buys (one look-up late, like the real thing) and records every order."""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.placed, self.pending = [], None

    async def call_tool(self, tool, args):
        if tool == 'get_orders':
            return self._ok({'result': [{'symbol': o['symbol'], 'type': o['type'], 'side': o['side'], 'qty': o['qty']}
                                        for o in self.placed if o['type'] == 'stop_limit']})
        if tool == 'place_crypto_order':
            self.placed.append(args)
            if args['side'] == 'buy':
                self.pending = [1, args]
            return self._ok({'id': 'x', 'status': 'accepted'})
        if tool == 'get_all_positions' and self.pending:
            self.pending[0] -= 1
            if self.pending[0] < 0:
                sym = self.pending[1]['symbol'].replace('/', '')
                self.positions = [p for p in self.positions if p['symbol'] != sym]
                self.positions.append({**pos(sym, 1, 100, 100), 'qty': '3.123456789',
                                       'qty_available': '3.123456789', 'market_value': '312'})
                self.pending = None
        return await super().call_tool(tool, args)


def speck(sym, qty='0.00000001', entry='102.012', value='0.000001'):
    return {'symbol': sym, 'asset_class': 'crypto', 'qty': qty, 'qty_available': qty,
            'market_value': value, 'avg_entry_price': entry, 'unrealized_pl': '0', 'unrealized_plpc': '0'}


class Leftovers(Base):
    def go(self, positions, coin):
        self.broker = Market(positions=positions)

        @contextlib.asynccontextmanager
        async def session(acct=None):
            yield self.broker
        sig = {'direction': 'bull', 'confidence': 0.9, 'reason': 't'}
        ranked = [(0.9, CryptoSpotHandler(), 'crypto', coin, sig, 100.0)]
        with mock.patch('mcp_client.mcp_session', session), mock.patch('notify.send'), \
                mock.patch('config.REGIME_ENABLE', False), \
                mock.patch('agent._ranked_signals', return_value=(ranked, [])), \
                contextlib.redirect_stdout(io.StringIO()):
            return asyncio.run(agent.run_live(ACCT))

    def orders(self, kind):
        return [o for o in self.broker.placed if o['type'] == kind]

    def test_speck_does_not_block_buying_any_coin(self):
        for coin in COINS:
            with self.subTest(coin):
                self.assertEqual(self.go([speck(coin.replace('/', ''))], coin)['new_trades'], 1)

    def test_speck_does_not_use_a_slot(self):
        specks = [speck(c.replace('/', '')) for c in COINS]
        self.assertEqual(self.go(specks, 'BTC/USD')['open_positions'], 1)

    def test_new_buy_over_a_speck_is_fully_protected_at_once(self):
        self.go([speck('BTCUSD')], 'BTC/USD')
        self.assertEqual([o['qty'] for o in self.orders('stop_limit')], ['3.123456789'])

    def test_stop_sells_everything_and_never_more(self):
        self.assertEqual(_sell_qty('130.25155101'), '130.251551010')      # B's real SOL balance
        self.assertEqual(_sell_qty('0.00000001'), '0.000000010')          # never '1E-8'
        self.assertEqual(_sell_qty('1.9999999999'), '1.999999999')        # down, never up

    def test_real_position_still_blocks_a_second_buy(self):
        r = self.go([{**pos('BTCUSD', 0.5, 100, 100), 'unrealized_plpc': '0'}], 'BTC/USD')
        self.assertEqual((r['new_trades'], r['open_positions']), (0, 1))

    def test_missing_value_counts_as_held(self):
        r = self.go([speck('BTCUSD', qty='0.5', entry='0', value='0')], 'BTC/USD')
        self.assertEqual(r['new_trades'], 0)

    def test_crashed_position_is_not_mistaken_for_a_speck(self):
        r = self.go([speck('BTCUSD', qty='100', entry='100', value='0.5')], 'BTC/USD')
        self.assertEqual(r['new_trades'], 0)


if __name__ == '__main__':
    unittest.main()
