"""
flatten.py — the emergency FULL-EXIT lever (Account C plan, rehearsed on paper B).

A deliberate, owner-commanded "sell everything → cash" sweep. Unlike a routine harvest
(harvest.py), this is NOT gated by the no-force-sell / cushion / floor rules — flattening
is the owner choosing to liquidate, which is allowed. Its ONE discipline is honesty about
the tax: every position is closed and EACH sell is written through the single disposal
logger (ledger.record_disposal, tagged kind='flatten'), so the moment the dust settles the
year-end Form 8949 / Schedule D sheet is already complete — Alpaca will NOT compute the tax
for you, so the bot does, into the same ledger every other exit uses. No sale slips past it.

Two independent kill switches exist (documented, by design):
  • Alpaca UI → "Close all positions"  — the REAL bot-independent emergency stop. It works
    even if this bot is down. BUT Alpaca files no gain/loss math for you, so if you use it,
    run `python flatten.py reconcile B` afterwards to mirror those exits into the tax ledger.
  • this `flatten` command            — the bot's own sweep: closes every position AND logs
    each disposal's FIFO basis + estimated tax in one honest pass.

Honest, like the rest: it shows the facts and does the math — no "safe/unsafe" verdict, no
advice. The tax number is a REHEARSAL ESTIMATE (federal + state, FIFO per-account); $0 is
actually charged on paper. Confirm real numbers with a tax pro against Alpaca Form 1099-DA.

Paper-only hard guard (same as cashout). Confirmed-only execution (--yes).

CLI:
  .venv/bin/python flatten.py preview   b           # read-only: what a full exit realizes
  .venv/bin/python flatten.py reconcile b           # after a UI "close all": log the exits
  .venv/bin/python flatten.py execute   b --yes     # acts on paper: sell all + log the tax

Design: docs/DESIGN_harvest.md  (emergency liquidation / flatten note)
"""
from __future__ import annotations
import asyncio, argparse
import config as C                                   # noqa: F401 (kept for parity/guard)
import ledger as LG
import cashout
from accounts import ACCOUNTS
from mcp_client import mcp_session, account as acct_info, call, to_pair, _norm


# ── per-position price helper ────────────────────────────────────────────────────
def _unit_price(p: dict) -> float:
    """Current price per unit = market_value / qty (the flatten fill estimate). The ledger
    needs qty in asset units (coins / contracts) and a per-unit price; proceeds = qty×price
    reconstructs the market value either way."""
    qty = abs(float(p.get('qty') or 0))
    mv = float(p.get('market_value') or 0)
    return round(mv / qty, 10) if qty > 1e-12 else 0.0


# ── PREVIEW (read-only) ──────────────────────────────────────────────────────────
async def preview(acct) -> dict:
    """What a full exit would realize RIGHT NOW. Read-only — moves nothing, writes nothing.

    The realized gain shown is the open positions' unrealized P&L (for this one-lot-per-symbol
    agent that equals the FIFO realized gain). The EXACT per-lot Form 8949 rows — including any
    long-term split taxed at the lower rate, and any pre-ledger 'BASIS UNKNOWN' flag — are the
    ones the disposal logger writes on execute; this estimate taxes the net at the short rate.
    """
    f = await cashout.facts(acct)
    rates = LG.tax_rates()
    legs = []
    for p in f['positions']:
        legs.append({'symbol': p['symbol'], 'asset': _norm(p['symbol']),
                     'is_crypto': p['is_crypto'], 'qty': p.get('qty'),
                     'price': _unit_price(p), 'proceeds': round(p['market_value'], 2),
                     'realized': round(p['unrealized_pl'], 2)})
    proceeds = round(sum(l['proceeds'] for l in legs), 2)
    realized = round(sum(l['realized'] for l in legs), 2)
    taxable = max(0.0, realized)
    est_tax = round(taxable * rates['short_combined'], 2)
    ts_before = LG.tax_summary(acct.name)              # tax already booked YTD (netted)
    return {
        'account': acct.name, 'equity': f['equity'], 'free_cash': f['free_cash'],
        'legs': legs, 'n_positions': len(legs), 'proceeds': proceeds,
        'realized_gain': realized, 'taxable_gain': round(taxable, 2),
        'rates': rates, 'est_tax_this_action': est_tax,
        'cash_after': round(f['free_cash'] + proceeds, 2),
        'tax_owed_ytd_before': ts_before['est_tax_owed'],
        'note': 'ESTIMATE only — not tax advice. Exact per-lot FIFO basis & term are written '
                'to the ledger on execute; reconcile against Alpaca Form 1099-DA.',
    }


# ── EXECUTE (the only acting step — confirmed, paper-only) ───────────────────────
async def execute(acct) -> dict:
    """Sell EVERY position on PAPER and log each disposal through the one tax logger.
    Caller must have confirmed (--yes). Order of operations:
      1. hard paper-only guard
      2. reconcile first — backfill any un-booked BUYS so FIFO basis is as complete as
         possible before we dispose (so fewer rows land as 'BASIS UNKNOWN')
      3. cancel resting stops, then per position: close 100%, THEN record_disposal(kind=
         'flatten') at the fill-estimate price — recorded only AFTER the close succeeds, so
         we never log a sale that didn't happen, and every sale IS logged (a position with
         no booked lot is recorded honestly with basis 0 + a flag, not skipped).
    """
    cashout._assert_paper()
    f = await cashout.facts(acct)
    if not f['positions']:
        return {'account': acct.name, 'executed': True, 'n_closed': 0, 'legs': [],
                'proceeds': 0.0, 'realized_gain': 0.0, 'est_tax_this_action': 0.0,
                'equity_after': round(f['equity'], 2),
                'tax_summary': LG.tax_summary(acct.name),
                'note': 'nothing to flatten — no open positions.'}

    # 2) reconcile first: mirror the broker book so any added/un-booked lot has basis.
    #    crypto-only (options aren't lot-tracked here); ledger-only, moves no money.
    if 'crypto' in acct.asset_classes:
        try:
            holdings, price_lookup = [], {}
            for p in f['positions']:
                if not p['is_crypto']:
                    continue
                a = _norm(p['symbol'])
                px = _unit_price(p)
                holdings.append({'asset': a, 'qty': abs(float(p.get('qty') or 0)), 'entry': px})
                price_lookup[a] = px
            LG.reconcile(acct.name, holdings, price_lookup, kind='flatten')
        except Exception as e:
            print(f"  ⚠️ pre-flatten reconcile skipped: {str(e)[:120]}")

    legs, errors = [], []
    async with mcp_session(acct) as s:
        try:
            await call(s, 'cancel_all_orders')          # clear resting stops first
        except Exception:
            pass
        for p in f['positions']:
            sym = to_pair(p['symbol']) if p['is_crypto'] else p['symbol']
            asset = _norm(p['symbol'])
            qty = abs(float(p.get('qty') or 0))
            price = _unit_price(p)
            if qty <= 1e-12:
                continue
            try:
                await call(s, 'close_position',
                           {'symbol_or_asset_id': sym, 'percentage': 100.0})
            except Exception as e:
                errors.append(f'close {sym} failed: {str(e)[:120]}')
                continue
            # sell succeeded → log it through the ONE disposal logger (can't be bypassed)
            d = LG.record_disposal(acct.name, asset, qty, price, kind='flatten',
                                   note='emergency full-exit (flatten)')
            legs.append({'symbol': p['symbol'], 'asset': asset, 'qty': round(qty, 10),
                         'price': price, 'proceeds': d['proceeds'],
                         'realized': d['gain_loss'], 'est_tax': d['est_tax'],
                         'cost_basis': d['cost_basis']})
        a = await acct_info(s)                           # post-sale equity

    equity_after = float(a.get('equity', f['equity']) or f['equity'])
    out = {
        'account': acct.name, 'executed': True, 'n_closed': len(legs), 'legs': legs,
        'proceeds': round(sum(l['proceeds'] for l in legs), 2),
        'realized_gain': round(sum(l['realized'] for l in legs), 2),
        'est_tax_this_action': round(sum(l['est_tax'] for l in legs), 2),
        'equity_after': round(equity_after, 2),
        'tax_summary': LG.tax_summary(acct.name),
        'note': 'Flatten complete on PAPER. Every exit is logged in the disposal ledger '
                '(kind=flatten). Year-end: python report.py ' + acct.name + '.',
    }
    if errors:
        out['errors'] = errors
    return out


# ── RECONCILE (log a UI "close all" after the fact) ──────────────────────────────
async def reconcile_only(acct) -> dict:
    """If you hit Alpaca's own "Close all positions" (the bot-independent kill switch), the
    positions vanished but no gain/loss was booked. This mirrors the current book into the
    ledger — any lot now gone is logged as a kind='flatten' disposal at its last entry price
    (an estimate; supply the real fill when reconciling to the 1099-DA). Ledger-only."""
    if 'crypto' not in acct.asset_classes:
        return {'account': acct.name, 'buys': [], 'sells': [],
                'note': 'reconcile is crypto-only (options are not lot-tracked here).'}
    f = await cashout.facts(acct)
    holdings, price_lookup = [], {}
    for p in f['positions']:
        if not p['is_crypto']:
            continue
        a = _norm(p['symbol'])
        px = _unit_price(p)
        holdings.append({'asset': a, 'qty': abs(float(p.get('qty') or 0)), 'entry': px})
        price_lookup[a] = px
    r = LG.reconcile(acct.name, holdings, price_lookup, kind='flatten')
    r['account'] = acct.name
    r['tax_summary'] = LG.tax_summary(acct.name)
    return r


# ── CLI / pretty-print ───────────────────────────────────────────────────────────
def _money(x) -> str:
    return f"${float(x):,.2f}"


def _print_preview(p: dict) -> None:
    r = p['rates']
    print(f"\n  Flatten preview — Account {p['account']}  (sell EVERYTHING → cash)")
    print(f"  {'equity':20}{_money(p['equity']):>16}")
    print(f"  {'free cash now':20}{_money(p['free_cash']):>16}")
    if not p['legs']:
        print("  • No open positions — nothing to flatten.")
    else:
        print(f"  • Would close {p['n_positions']} position(s):")
        for l in p['legs']:
            print(f"     sell 100% {l['symbol']:16} ~{_money(l['proceeds']):>12}"
                  f"   realizes {l['realized']:+,.2f}")
        print(f"  • Proceeds to cash: {_money(p['proceeds'])}  → cash after ~{_money(p['cash_after'])}")
        print(f"  • Realized gain/loss this action: {p['realized_gain']:+,.2f}")
        print(f"  • Taxable gain {_money(p['taxable_gain'])} × {r['short_combined']*100:.0f}% "
              f"(fed {r['fed_short']*100:.0f}% + state {r['state']*100:.0f}%) "
              f"→ est. tax {_money(p['est_tax_this_action'])}")
        print(f"  • Tax already booked YTD (est, netted): {_money(p['tax_owed_ytd_before'])}")
    print(f"  ℹ️ {p['note']}")
    print("  (not financial advice; tax figures are ESTIMATES, not tax advice. $0 charged on paper.)")


def _print_execute(p: dict) -> None:
    print(f"\n  Flatten EXECUTED (paper) — Account {p['account']}")
    if p['n_closed'] == 0 and not p.get('legs'):
        print(f"  • {p['note']}")
        return
    for l in p['legs']:
        print(f"     closed {l['symbol']:16} ~{_money(l['proceeds']):>12}"
              f"   realized {l['realized']:+,.2f}   est tax {_money(l['est_tax'])}"
              + ("  ⚠️BASIS UNKNOWN" if l['cost_basis'] == 0 and l['realized'] > 0 else ""))
    print(f"  • Closed {p['n_closed']} position(s). Proceeds {_money(p['proceeds'])}, "
          f"realized {p['realized_gain']:+,.2f}, est tax this action {_money(p['est_tax_this_action'])}.")
    print(f"  • Equity after: {_money(p['equity_after'])}")
    ts = p['tax_summary']
    print(f"  • Tax owed YTD now (est, netted): {_money(ts['est_tax_owed'])}  "
          f"({ts['disposals']} disposals booked)")
    if p.get('errors'):
        for e in p['errors']:
            print(f"  ✖ {e}")
    print(f"  ℹ️ {p['note']}")


def _print_reconcile(r: dict) -> None:
    print(f"\n  Reconcile — Account {r['account']}  (log exits from a UI 'close all')")
    if not r.get('sells') and not r.get('buys'):
        print(f"  • Nothing to log — ledger already matches the book."
              + (f" {r.get('note','')}" if r.get('note') else ""))
    for a, q, gl in r.get('sells', []):
        print(f"     logged exit {a:14} qty {q}   realized {gl:+,.2f}")
    for a, q in r.get('buys', []):
        print(f"     backfilled buy {a:14} qty {q}")
    if r.get('tax_summary'):
        print(f"  • Tax owed YTD now (est): {_money(r['tax_summary']['est_tax_owed'])}")


def main() -> None:
    ap = argparse.ArgumentParser(description='Emergency full-exit (flatten) — paper rehearsal.')
    ap.add_argument('cmd', choices=['preview', 'execute', 'reconcile'])
    ap.add_argument('acct', nargs='?', default='B')
    ap.add_argument('--yes', action='store_true', help='required to actually execute')
    args = ap.parse_args()
    acct = ACCOUNTS.get(args.acct.upper())
    if not acct:
        raise SystemExit(f'unknown account {args.acct!r} (use A or B)')

    if args.cmd == 'preview':
        _print_preview(asyncio.run(preview(acct)))
    elif args.cmd == 'reconcile':
        _print_reconcile(asyncio.run(reconcile_only(acct)))
    elif args.cmd == 'execute':
        if not args.yes:
            print("Refusing to flatten without --yes. Here's the preview instead:")
            _print_preview(asyncio.run(preview(acct)))
            return
        _print_execute(asyncio.run(execute(acct)))


if __name__ == '__main__':
    main()
