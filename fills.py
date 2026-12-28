"""
fills.py — build the tax ledger from Alpaca's OWN records (paper rehearsal on Account B).

Every time it's needed, sync() downloads the account's full history of fills and crypto fees
and rebuilds lots-<acct>.csv + disposals-<acct>.csv from scratch. So:
  • prices, dates and fees are the real ones — nothing is estimated from today's price;
  • it doesn't matter HOW a sale happened (agent exit, broker stop between runs, flatten,
    cash-out, or Alpaca's own "Close all positions") — if Alpaca filled it, it's in the ledger;
  • an order Alpaca refused has no fill, so it can never be recorded as a sale;
  • there's no state to lose between cloud runs, and nothing to publish to the public repo.

Fees: a BUY fee is taken in coins (you receive fewer coins for the same dollars, so the fee is
part of the cost basis); a SELL fee is taken in dollars (it reduces the proceeds). Alpaca posts
fees in batches without naming the fill, so each batch is spread over the fills it covers in
proportion to size: the total is exact, the split between same-moment fills is approximate.

Scope: crypto traded in USD. Option/stock fills are counted and reported as NOT included.
Reads only — never trades. ESTIMATES only, not tax advice.
"""
from __future__ import annotations
import datetime as dt
from collections import Counter
import ledger as LG
from mcp_client import mcp_session, activities, crypto_positions, _norm

_QTY_EPS = 1e-6          # coin differences below this are rounding dust


def _when(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(LG._ET)


def _spread(fees: list, legs: list, key: str) -> list:
    """Spread each fee batch over the not-yet-charged fills that came before it, by dollar size.
    `fees`: [(when, amount)]. Returns the fees that had no earlier fill to attach to."""
    orphans, charged, last = [], set(), []
    batches: dict = {}
    for when, amount in fees:
        batches[when] = batches.get(when, 0.0) + amount
    for when, amount in sorted(batches.items()):
        new = [i for i, l in enumerate(legs) if i not in charged and l['ts'] <= when]
        last = new or last                     # a late extra batch joins the previous group
        if not last:
            orphans.append((when, amount))
            continue
        charged.update(last)
        total = sum(legs[i]['gross'] for i in last)
        for i in last:
            legs[i][key] += amount * (legs[i]['gross'] / total if total else 1 / len(last))
    for i, l in enumerate(legs):
        l['fee_posted'] = i in charged
    return orphans


def to_events(fills: list, fees: list) -> dict:
    """Pure: Alpaca activity rows → ledger events (net of fees), plus anything left out."""
    legs, skipped = [], Counter()
    for f in fills:
        when = _when(f['transaction_time'])
        if not str(f['symbol']).upper().endswith('/USD'):
            skipped[when.year] += 1
            continue
        qty, price = float(f['qty']), float(f['price'])
        legs.append({'ts': when, 'side': 'buy' if f['side'] == 'buy' else 'sell',
                     'asset': _norm(f['symbol']), 'qty': qty, 'gross': qty * price,
                     'order_id': f.get('order_id') or f['id'], 'fee_qty': 0.0, 'fee_usd': 0.0,
                     'fee_posted': False})
    legs.sort(key=lambda l: l['ts'])

    fees = [x for x in fees if x.get('status') in (None, 'executed')]
    coin = [x for x in fees if x.get('symbol') and float(x.get('qty') or 0)]
    usd = [x for x in fees if float(x.get('net_amount') or 0)]
    warnings = []
    for asset in {_norm(x['symbol']) for x in coin}:
        orphans = _spread([(_when(x['created_at']), -float(x['qty'])) for x in coin
                           if _norm(x['symbol']) == asset],
                          [l for l in legs if l['side'] == 'buy' and l['asset'] == asset], 'fee_qty')
        warnings += [f'{asset} fee of {a:g} coins matches no purchase, so it was left out'
                     for _, a in orphans]
    orphans = _spread([(_when(x['created_at']), -float(x['net_amount'])) for x in usd],
                      [l for l in legs if l['side'] == 'sell'], 'fee_usd')
    warnings += [f'fee of ${a:,.2f} matches no sale, so it was left out' for _, a in orphans]

    events = [{'ts': l['ts'], 'side': l['side'], 'asset': l['asset'], 'order_id': l['order_id'],
               'qty': l['qty'] - l['fee_qty'],            # buy fee: fewer coins, same dollars
               'amount': l['gross'] - l['fee_usd']}       # sell fee: fewer dollars
              for l in legs]
    return {'events': events, 'skipped': dict(skipped), 'warnings': warnings,
            'fees_pending': sum(not l['fee_posted'] for l in legs)}


def compare(name: str, positions: list) -> list:
    """Check the rebuilt ledger against what Alpaca says is held. Any gap is reported, never
    'fixed' by inventing a sale: coins that left without a fill were moved, not sold."""
    held = {_norm(p['symbol']): float(p.get('qty') or 0) for p in positions}
    booked: dict = {}
    for lot in LG.open_lots(name):
        booked[lot['asset']] = booked.get(lot['asset'], 0.0) + float(lot['qty_remaining'])
    out = []
    for a in sorted(set(held) | set(booked)):
        gap = booked.get(a, 0.0) - held.get(a, 0.0)
        if gap > _QTY_EPS:
            out.append(f'{a}: ledger has {gap:g} more coins than Alpaca, with no sale on record '
                       '(a transfer out, or a fee not posted yet?). NOT logged as a sale.')
        elif gap < -_QTY_EPS:
            out.append(f'{a}: Alpaca holds {-gap:g} more coins than were bought there '
                       '(a transfer in?). Their cost basis is missing from the ledger.')
    return out


async def sync_session(acct, session) -> dict:
    """Rebuild `acct`'s tax ledger over an open session. Raises if Alpaca can't be read in
    full — a stale or partial ledger must never pass for a complete one."""
    r = to_events(await activities(session, 'FILL'), await activities(session, 'CFEE'))
    LG.rebuild(acct.name, r['events'])
    return {'account': acct.name, 'fills': len(r['events']), 'skipped': r['skipped'],
            'fees_pending': r['fees_pending'],
            'warnings': r['warnings'] + compare(acct.name, await crypto_positions(session)),
            'tax_summary': LG.tax_summary(acct.name)}


async def sync(acct) -> dict:
    async with mcp_session(acct) as s:
        return await sync_session(acct, s)


def notes(r: dict, year: int | None = None) -> list:
    """The things a reader of these tax numbers must know, in plain words."""
    out = list(r['warnings'])
    n = r['skipped'].get(year, 0) if year else sum(r['skipped'].values())
    if n:
        out.append(f"{n} option/stock fill(s){f' in {year}' if year else ''} are NOT included — "
                   "this ledger covers crypto only. Use Alpaca's own tax form for those.")
    if r['fees_pending']:
        out.append(f"{r['fees_pending']} fill(s) have no fee posted yet; run this again later.")
    return out
