"""
strategy_results.py — how each strategy has done, from Alpaca's own records. Read-only.

Run:  ./run.sh strategies b

One row per label: finished trades, win rate, average result and profit or loss, all after fees.
Crypto only. A few trades prove nothing either way.
"""
from __future__ import annotations
import asyncio, sys
import fills as FL
import strategies as ST
from accounts import get_account
from mcp_client import activities, buy_orders, crypto_positions, mcp_session, _norm

OLD = 'BEFORE LABELS'


def tally(fill_rows: list, fee_rows: list, orders: list) -> dict:
    """{label: {closed, wins, pnl, spent, open}}. Sales use up the oldest coins first."""
    label_of = {o['id']: (ST.read_id(o.get('client_order_id')) or (OLD,))[0] for o in orders}
    buys, lots = {}, {}
    for e in FL.to_events(fill_rows, fee_rows)['events']:
        if e['side'] == 'buy':
            b = buys.setdefault(e['order_id'], {'label': label_of.get(e['order_id'], OLD), 'qty': 0.0,
                                                'left': 0.0, 'cost': 0.0, 'back': 0.0})
            b['qty'] += e['qty']; b['left'] += e['qty']; b['cost'] += e['amount']
            if b not in lots.setdefault(e['asset'], []):
                lots[e['asset']].append(b)
            continue
        need, price = e['qty'], e['amount'] / e['qty'] if e['qty'] else 0.0
        for b in lots.get(e['asset'], []):
            used = min(need, b['left'])
            b['left'] -= used; b['back'] += used * price; need -= used
    out: dict = {}
    for b in buys.values():
        r = out.setdefault(b['label'], {'closed': 0, 'wins': 0, 'pnl': 0.0, 'spent': 0.0, 'open': 0})
        if b['left'] > b['qty'] * 0.001:              # a leftover speck still counts as finished
            r['open'] += 1
            continue
        gain = b['back'] - b['cost']
        r['closed'] += 1; r['wins'] += gain > 0; r['pnl'] += gain; r['spent'] += b['cost']
    return out


def render(name: str, t: dict, holding: list) -> str:
    L = [f'Strategy results — account {name} (crypto, after fees)', '',
         f"{'Label':14}{'Finished':>9}{'Won':>7}{'Average':>9}{'Profit/loss':>13}{'Open':>6}"]
    for label in [*ST.LABELS, OLD]:
        r = t.get(label)
        if not r:
            if label != OLD:
                L.append(f'{label:14}{0:>9}{"-":>7}{"-":>9}{"-":>13}{0:>6}')
            continue
        n = r['closed']
        L.append(f"{label:14}{n:>9}" + (f"{r['wins'] / n:>7.0%}{r['pnl'] / r['spent']:>+9.1%}{r['pnl']:>+13,.2f}"
                                       if n else f'{"-":>7}{"-":>9}{"-":>13}') + f"{r['open']:>6}")
    if holding:
        L += ['', 'Holding now: ' + ', '.join(holding)]
    if OLD in t:
        L += ['', f'{OLD}: bought before labels existed (all by the MOMENTUM rule, including quick setup tests).']
    return '\n'.join(L + ['', 'A few trades prove nothing either way. Not financial advice.'])


async def main(name: str) -> None:
    from instruments.crypto import _is_leftover
    acct = get_account(name)
    async with mcp_session(acct) as s:
        f, fees = await activities(s, 'FILL'), await activities(s, 'CFEE')
        orders, held = await buy_orders(s, all_pages=True), await crypto_positions(s)
    newest = {}
    for o in sorted(orders, key=lambda o: str(o.get('filled_at') or '')):
        if float(o.get('filled_qty') or 0) > 0:
            newest[_norm(o['symbol'])] = (ST.read_id(o.get('client_order_id')) or ('no label',))[0]
    holding = [f"{p['symbol']} [{newest.get(_norm(p['symbol']), 'no label')}] {float(p.get('unrealized_plpc') or 0):+.1%}"
               for p in held if not _is_leftover(p)]
    print(render(acct.name, tally(f, fees, orders), holding))


if __name__ == '__main__':
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else 'B'))
