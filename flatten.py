"""
flatten.py — the emergency FULL-EXIT lever (Account C plan, rehearsed on paper B).

A deliberate, owner-commanded "sell everything → cash". Unlike a routine harvest (harvest.py)
it is NOT gated: choosing to liquidate is the owner's call. Its one discipline is honesty about
the tax: after selling, the tax ledger is rebuilt from Alpaca's own records (fills.py), so every
line uses the real purchase price, sale price, dates and fees. A sale Alpaca refused, or hasn't
filled, is reported as NOT sold.

Two independent kill switches exist (by design):
  • Alpaca UI → "Close all positions" — the REAL bot-independent emergency stop. It works even if
    this bot is down. It doesn't pause the agent, so also run `flatten.py pause b`. Alpaca won't do the tax
    math, so run `flatten.py reconcile b` afterwards.
  • this command — pauses the agent's buying, cancels every order, sells every position, confirms each fill,
    logs the tax. The agent stays in cash until `flatten.py resume b`.

Options and shares are sold too, but the tax ledger covers crypto only, and it says so.
No "safe/unsafe" verdict, no advice. Tax numbers are ESTIMATES; confirm them with a tax pro
against Alpaca Form 1099-DA. Paper-only: the live connection must identify as a paper account.

CLI:
  .venv/bin/python flatten.py preview   b           # trades nothing: what a full exit realizes
  .venv/bin/python flatten.py reconcile b           # trades nothing: refresh the tax ledger
  .venv/bin/python flatten.py execute   b --yes     # ACTS on paper: sell all, log the tax, pause buying
  .venv/bin/python flatten.py pause     b           # the agent buys nothing; sell rules and stops keep working
  .venv/bin/python flatten.py resume    b           # let it buy again

Design: docs/DESIGN_harvest.md  (emergency liquidation / flatten note)
"""
from __future__ import annotations
import argparse, asyncio
import cashout, fills
import ledger as LG
from accounts import get_account
from mcp_client import (mcp_session, account as acct_info, call, to_pair, _norm, BrokerError,
                        assert_paper_account, submit_close, wait_filled, open_crypto_orders,
                        cancel_order, set_pause)

_DUST = 0.01            # a position worth less than a cent: Alpaca may refuse to sell it


def _unit_price(p: dict) -> float:
    qty = abs(float(p.get('qty') or 0))
    return abs(float(p.get('market_value') or 0)) / qty if qty > 1e-12 else 0.0


def _not_in_ledger(positions: list) -> list:
    names = [p['symbol'] for p in positions if not p['is_crypto']]
    return [f"{', '.join(names)}: the tax ledger covers crypto only, so use Alpaca's own tax form."] if names else []


# ── PREVIEW (trades nothing) ─────────────────────────────────────────────────────
async def preview(acct) -> dict:
    """What a full exit would realize RIGHT NOW, using the real FIFO lots at current prices."""
    f = await cashout.facts(acct)
    synced = await fills.sync(acct)
    rates = LG.tax_rates()
    legs, gain, notes = [], {'short': 0.0, 'long': 0.0}, fills.notes(synced) + _not_in_ledger(f['positions'])
    for p in f['positions']:
        if p['is_crypto']:
            sim = LG.simulate_sale(acct.name, _norm(p['symbol']), abs(float(p['qty'] or 0)),
                                   _unit_price(p))
            g = sim['gain']
            if sim['basis_unknown']:
                notes.append(f"{p['symbol']}: purchase price missing, so its gain is overstated.")
        else:
            g = {'short': p['unrealized_pl'], 'long': 0.0}
        for term in gain:
            gain[term] += g[term]
        legs.append({'symbol': p['symbol'], 'is_crypto': p['is_crypto'], 'qty': p['qty'],
                     'proceeds': round(p['market_value'], 2), 'realized': round(sum(g.values()), 2)})
    proceeds = round(sum(l['proceeds'] for l in legs), 2)
    return {
        'account': acct.name, 'equity': f['equity'], 'free_cash': f['free_cash'], 'legs': legs,
        'proceeds': proceeds, 'cash_after': round(f['free_cash'] + proceeds, 2),
        'realized_gain': round(sum(gain.values()), 2), 'rates': rates,
        'est_tax_this_action': round(max(0.0, gain['short']) * rates['short_combined']
                                     + max(0.0, gain['long']) * rates['long_combined'], 2),
        'tax_owed_ytd_before': synced['tax_summary']['est_tax_owed'], 'notes': notes,
    }


# ── EXECUTE (the only acting step — confirmed, paper-only) ───────────────────────
async def _clear_orders(s, ours: set, tries: int = 8) -> None:
    """Cancel every open order except our own sales, and wait until they are gone: an open buy could still fill."""
    for _ in range(tries):
        left = [o for o in await open_crypto_orders(s) if o.get('id') not in ours]
        if not left:
            return
        for o in left:
            try:
                await cancel_order(s, o['id'])
            except Exception:
                pass                                    # already filled or cancelled; the next look decides
        await asyncio.sleep(1)
    raise BrokerError(f"{len(left)} order(s) still open: {', '.join(str(o.get('symbol')) for o in left)}")


async def _still_held(s, symbol: str, looks: int = 6) -> bool:
    """Alpaca's list can lag behind a sale, so look a few times before saying a coin is still there."""
    for _ in range(looks):
        await asyncio.sleep(2)
        try:
            if symbol not in [p['symbol'] for p in await cashout.positions(s)]:
                return False
        except Exception:
            pass                                        # can't tell: assume it is still held
    return True


async def execute(acct, fill_timeout: float = 30.0, fee_wait: float = 3.0, rounds: int = 4) -> dict:
    """Sell EVERY position on PAPER. Caller must have confirmed (--yes). Pauses the agent's buying, then cancels
    orders and sells what is held, and looks again until nothing is left (a buy may fill in the middle). Then
    rebuilds the tax ledger from Alpaca's records. One failure never stops the rest from being sold."""
    sold, failed, dust, seen = [], [], [], {}
    ours, skip = set(), set()                           # our sale order ids; symbols not to try again
    ledger, ledger_error = None, None
    async with mcp_session(acct) as s:
        await assert_paper_account(s)
        try:
            await set_pause(s, True)                    # first, so a scheduled run can't buy it all back
            paused = True
        except Exception:
            paused = False
        try:
            await call(s, 'cancel_all_orders')          # resting stops hold the coins
        except Exception:
            pass                                        # _clear_orders tries one by one and reports what's left
        for n in range(rounds):
            problems = []                               # only what is still wrong after the last look counts
            try:
                await _clear_orders(s, ours)
            except Exception as e:
                problems.append(f'could not cancel all orders: {str(e)[:160]}')
            try:
                held = [p for p in await cashout.positions(s) if p['symbol'] not in skip]
            except Exception as e:
                problems.append(f'could not read your positions: {str(e)[:160]}')
                await asyncio.sleep(2)
                continue
            if not held:
                break
            if n == rounds - 1:
                problems.append(f"still held: {', '.join(p['symbol'] for p in held)}")
                break
            submitted = []
            for p in held:
                seen[p['symbol']] = p
                try:
                    oid = await submit_close(s, to_pair(p['symbol']) if p['is_crypto'] else p['symbol'])
                    submitted.append((p, oid)); ours.add(oid)
                except Exception as e:
                    if p['symbol'] in [x['symbol'] for x in sold] and not await _still_held(s, p['symbol']):
                        continue                        # already sold; the list was out of date
                    skip.add(p['symbol'])
                    if abs(p['market_value']) < _DUST:
                        dust.append(p['symbol'])
                    else:
                        failed.append(f"{p['symbol']} NOT sold: {str(e)[:200]}")
            for p, oid in submitted:
                LG.tag_order(acct.name, oid, 'flatten')
                try:
                    o = await wait_filled(s, oid, timeout=fill_timeout)
                    sold.append({'symbol': p['symbol'], 'order_id': oid, 'qty': o.get('filled_qty'),
                                 'price': o.get('filled_avg_price')})
                except Exception as e:
                    if p['symbol'] in [x['symbol'] for x in sold] and not await _still_held(s, p['symbol']):
                        continue
                    skip.add(p['symbol'])
                    failed.append(f"{p['symbol']} sale NOT confirmed: {str(e)[:200]}")
            await asyncio.sleep(1)                      # let Alpaca's position list catch up
        failed += problems
        try:
            for attempt in range(5):                    # fees post a few seconds after a fill
                ledger = await fills.sync_session(acct, s)
                if not ledger['fees_pending']:
                    break
                await asyncio.sleep(fee_wait)
        except Exception as e:
            ledger_error = (f'sales went through but the tax ledger was NOT updated: '
                            f'{str(e)[:200]}. Run: ./run.sh flatten reconcile {acct.name.lower()}')
        try:
            equity = float((await acct_info(s)).get('equity'))
        except Exception:
            equity = None
    if ledger:
        for x in sold:                                  # the real, booked result of each sale
            rows = [r for r in LG.disposals(acct.name) if r['order_id'] == x['order_id']]
            if rows:
                x['proceeds'] = round(sum(float(r['proceeds']) for r in rows), 2)
                x['realized'] = round(sum(float(r['gain_loss']) for r in rows), 2)
    return {'account': acct.name, 'sold': sold, 'failed': failed, 'dust': dust,
            'complete': not failed, 'paused': paused, 'equity_after': equity, 'ledger_error': ledger_error,
            'tax_summary': ledger and ledger['tax_summary'],
            'notes': (fills.notes(ledger) if ledger else []) + _not_in_ledger(list(seen.values()))}


async def set_paused(acct, on: bool) -> None:
    """Stop or restart the agent's BUYING on this account. Sell rules and stops keep working either way."""
    async with mcp_session(acct) as s:
        await set_pause(s, on)


# ── CLI / pretty-print ───────────────────────────────────────────────────────────
def _money(x) -> str:
    return f"${float(x):,.2f}"


def _print_notes(notes: list) -> None:
    for n in notes:
        print(f"  ⚠️ {n}")


def _print_preview(p: dict) -> None:
    r = p['rates']
    print(f"\n  Flatten preview — Account {p['account']}  (sell EVERYTHING → cash)")
    print(f"  {'equity':20}{_money(p['equity']):>16}")
    print(f"  {'free cash now':20}{_money(p['free_cash']):>16}")
    if not p['legs']:
        print("  • No open positions — nothing to flatten.")
    for l in p['legs']:
        print(f"     sell 100% {l['symbol']:16} ~{_money(l['proceeds']):>12}"
              f"   realizes {l['realized']:+,.2f}")
    if p['legs']:
        print(f"  • Proceeds to cash: ~{_money(p['proceeds'])}  → cash after ~{_money(p['cash_after'])}")
        print(f"  • Gain/loss from this action: {p['realized_gain']:+,.2f}  → est. tax "
              f"{_money(p['est_tax_this_action'])} (short-term {r['short_combined']:.0%}, "
              f"long-term {r['long_combined']:.0%}; before the sale fee)")
    print(f"  • Tax already booked this year (est, netted): {_money(p['tax_owed_ytd_before'])}")
    _print_notes(p['notes'])
    print("  • execute also pauses the agent's buying until you run: flatten resume")
    print("  (nothing was traded. ESTIMATES only — not financial or tax advice.)")


def _print_execute(p: dict) -> None:
    head = 'complete' if p['complete'] else '⚠️ NOT COMPLETE — read the ✖ lines'
    print(f"\n  Flatten (paper) — Account {p['account']}: {head}")
    if not (p['sold'] or p['failed'] or p['dust']):
        print("  • No open positions — nothing to flatten.")
    for l in p['sold']:
        tax = (f"proceeds {_money(l['proceeds'])}   gain/loss {l['realized']:+,.2f}"
               if 'realized' in l else 'not in the tax ledger (see notes)')
        print(f"     sold {l['qty']} {l['symbol']} @ {l['price']}   {tax}")
    for e in p['failed']:
        print(f"  ✖ {e}")
    if p['failed']:
        print("  ✖ Check your positions in Alpaca. Stops were cancelled; the agent puts them back on "
              "its next run.")
    if p['paused']:
        print("  • The agent's buying is PAUSED, in the cloud too. To let it buy again: "
              f"./run.sh flatten resume {p['account'].lower()}")
    else:
        print("  ✖ NOT PAUSED: the agent may buy again on its next run. Turn off this account's trade workflow "
              "on GitHub (Actions tab) and stop any local autopilot.")
    if p['dust']:
        print(f"  • Left behind, worth under 1 cent: {', '.join(p['dust'])}")
    if p['equity_after'] is not None:
        print(f"  • Equity after: {_money(p['equity_after'])}")
    if p['ledger_error']:
        print(f"  ✖ {p['ledger_error']}")
    else:
        ts = p['tax_summary']
        print(f"  • Tax owed this year (est, netted): {_money(ts['est_tax_owed'])}  "
              f"({ts['disposals']} sales booked)")
    _print_notes(p['notes'])
    print("  (ESTIMATES only — not tax advice.)")


def _print_reconcile(r: dict) -> None:
    ts = r['tax_summary']
    print(f"\n  Tax ledger refreshed from Alpaca's records — Account {r['account']}")
    print(f"  • {r['fills']} crypto fills read; {ts['disposals']} sales booked for {ts['year']}")
    print(f"  • Net gain/loss {ts['year']}: {ts['net_gain']:+,.2f}  → est. tax owed "
          f"{_money(ts['est_tax_owed'])}")
    _print_notes(fills.notes(r))
    print("  (nothing was traded. ESTIMATES only — not tax advice.)")


def main() -> None:
    ap = argparse.ArgumentParser(description='Emergency full-exit (flatten) — paper rehearsal.')
    ap.add_argument('cmd', choices=['preview', 'execute', 'reconcile', 'pause', 'resume'])
    ap.add_argument('acct', nargs='?', default='B')
    ap.add_argument('--yes', action='store_true', help='required to actually execute')
    args = ap.parse_args()
    acct = get_account(args.acct)

    if args.cmd == 'reconcile':
        _print_reconcile(asyncio.run(fills.sync(acct)))
    elif args.cmd in ('pause', 'resume'):
        asyncio.run(set_paused(acct, args.cmd == 'pause'))
        print(f"  Account {acct.name}: buying is " + ('PAUSED. Sell rules and stops keep working.'
              if args.cmd == 'pause' else 'on again from the next run.'))
    elif args.cmd == 'execute' and args.yes:
        p = asyncio.run(execute(acct))
        _print_execute(p)
        if not (p['complete'] and p['paused']) or p['ledger_error']:
            raise SystemExit(1)
    else:
        if args.cmd == 'execute':
            print("Refusing to flatten without --yes. Here's the preview instead:")
        _print_preview(asyncio.run(preview(acct)))


if __name__ == '__main__':
    main()
