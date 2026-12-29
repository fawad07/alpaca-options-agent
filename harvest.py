"""
harvest.py — the profit-harvest SAFETY GATE (Account C plan, rehearsed on paper B).

The owner proposes an amount to harvest; this gate rule-checks it and reports either
ALLOWED or BLOCKED with the single binding reason — and always computes max_safe_harvest,
the largest amount that would pass every check. It is a MECHANICAL gate against the locked
Decision-2 rules, not financial advice, and it never moves money (the owner withdraws by
hand; on paper B the ledger can hard-block, on real C the bot only withholds its OK).

Checks (all must pass; the most restrictive sets max_safe):
  1 profit-only     amount <= harvestable profit (equity - basis)
  2 cushion         after harvest, equity >= (1 + cushion_pct) * basis      [default 30%]
  4 no force-sell   amount <= settled free cash — never liquidate a stop-protected position
                    to fund a withdrawal (a deliberate `flatten` is a separate lever)
  5 tax reserve     keep enough cash to cover estimated tax, for this year and earlier ones, until you
                    record it as paid; amount <= free_cash - tax_owed
  6 floor           keep equity >= FLOOR so the strategy can still trade      [default $500]
Check 3 (mid-drawdown) is NOT a gate — only an informational note, never a veto.
Advisory (not a gate): a rail-minimum / fee note when the amount is too small to withdraw
efficiently (the binding early-stage constraint — see docs/DESIGN_harvest.md).

Tax numbers are ESTIMATES (ledger.tax_summary), never tax advice. basis + tax come from
ledger.py; live equity / cash / positions from cashout.facts.

Design: docs/DESIGN_harvest.md  (Decisions 1, 2, 4)
"""
from __future__ import annotations
import asyncio
import config as C
import ledger as LG

_EPS = 1e-6


# ── pure evaluation (no I/O — fully testable) ───────────────────────────────────
def evaluate(amount: float, *, equity: float, basis: float, free_cash: float,
             positions: list | None = None, tax_owed: float = 0.0,
             cushion_pct: float | None = None, floor: float | None = None,
             min_useful: float | None = None, wallet_fee_pct: float | None = None) -> dict:
    """Pure safety-gate math. Returns per-check results, the binding reason, max_safe_harvest,
    advisory notes, and an overall ALLOWED/BLOCKED verdict. Moves nothing."""
    amount = round(float(amount), 2)
    equity = float(equity)
    basis = float(basis)
    free_cash = max(0.0, float(free_cash))
    tax_owed = max(0.0, float(tax_owed))
    positions = positions or []
    cushion_pct = C.HARVEST_CUSHION_PCT if cushion_pct is None else float(cushion_pct)
    floor = C.HARVEST_FLOOR if floor is None else float(floor)
    min_useful = C.HARVEST_MIN_USEFUL if min_useful is None else float(min_useful)
    wallet_fee_pct = C.HARVEST_WALLET_FEE_PCT if wallet_fee_pct is None else float(wallet_fee_pct)

    harvestable = max(0.0, equity - basis)

    # per-check CAPS on the harvest amount (each "amount must be <= cap")
    caps = {
        1: ('profit-only', harvestable,
            f"only profit is harvestable: equity ${equity:,.2f} − basis ${basis:,.2f} "
            f"= ${harvestable:,.2f}"),
        2: (f'{cushion_pct:.0%} cushion', max(0.0, equity - (1.0 + cushion_pct) * basis),
            f"must keep equity ≥ {1 + cushion_pct:.2f}× basis "
            f"(${(1 + cushion_pct) * basis:,.2f})"),
        4: ('no force-sell', free_cash,
            f"harvest only settled cash (${free_cash:,.2f}); won't liquidate a "
            f"stop-protected position to fund a withdrawal"),
        5: ('tax reserve', max(0.0, free_cash - tax_owed),
            f"keep ${tax_owed:,.2f} back for estimated tax not yet recorded as paid"),
        6: ('floor', max(0.0, equity - floor),
            f"must keep equity ≥ floor ${floor:,.2f}"),
    }

    checks = []
    for n, (label, cap, why) in sorted(caps.items()):
        passed = amount <= cap + _EPS
        checks.append({'n': n, 'label': label, 'cap': round(cap, 2),
                       'passed': passed, 'why': why})

    max_safe = round(max(0.0, min(c['cap'] for c in checks)), 2)
    # the binding check = the one whose cap equals max_safe (most restrictive); ties → lowest n
    binding = min((c for c in checks if abs(c['cap'] - max_safe) < 0.01),
                  key=lambda c: c['n'], default=checks[0])

    # overall verdict
    if amount <= 0:
        allowed, headline = False, 'Enter an amount greater than $0.'
    elif amount > equity + _EPS:
        allowed, headline = False, f"${amount:,.2f} exceeds total equity ${equity:,.2f}."
    else:
        failed = [c for c in checks if not c['passed']]
        allowed = not failed
        if allowed:
            headline = f"ALLOWED — ${amount:,.2f} passes all safety checks."
        else:
            f0 = min(failed, key=lambda c: c['cap'])   # tightest failing check
            headline = (f"BLOCKED by check {f0['n']} ({f0['label']}): {f0['why']}. "
                        f"Max safe now = ${max_safe:,.2f}.")

    # ── advisory notes (never a veto) ──────────────────────────────────────────
    notes = []
    if basis <= _EPS:
        notes.append("⚠️ No deposits recorded (basis $0) — all equity reads as profit. "
                     "Record your contributions (ledger.record_deposit) before trusting check 1.")
    underwater = [p for p in positions if float(p.get('unrealized_pl', 0) or 0) < 0]
    if underwater:
        dd = sum(float(p['unrealized_pl']) for p in underwater)
        notes.append(f"ℹ️ mid-drawdown (not a gate): {len(underwater)} open position(s) underwater "
                     f"(unrealized ${dd:,.2f}) — taking profit now is still your call.")
    if 0 < amount < min_useful:
        fee = amount * wallet_fee_pct
        notes.append(f"ℹ️ rail minimum (not a gate): ${amount:,.2f} is below a typical "
                     f"withdrawal minimum (~${min_useful:,.0f}); a crypto wallet may reject it and "
                     f"the ~${fee:,.2f} fee is a large share. Confirm the rail's minimum in-app.")

    return {
        'amount': amount, 'allowed': allowed, 'headline': headline,
        'equity': round(equity, 2), 'basis': round(basis, 2),
        'harvestable_profit': round(harvestable, 2), 'free_cash': round(free_cash, 2),
        'tax_owed': round(tax_owed, 2), 'max_safe_harvest': max_safe,
        'binding': {'n': binding['n'], 'label': binding['label']},
        'checks': checks, 'notes': notes,
    }


# ── live wrappers (gather the numbers, then evaluate) ───────────────────────────
async def _inputs(acct, year=None) -> dict:
    import cashout, fills
    f = await cashout.facts(acct)
    synced = await fills.sync(acct)          # tax owed must come from Alpaca's current records
    ts = LG.tax_summary(acct.name, year)
    # On paper, withdrawn cash stays in the account, so take it off equity or it could be approved again.
    # cashout.facts has already taken it off free cash. Real withdrawals have already left.
    gone = f['withdrawn'] if f['paper'] else 0.0
    return {'equity': f['equity'] - gone, 'basis': LG.basis(acct.name),
            'free_cash': f['free_cash'], 'positions': f['positions'],
            'tax_owed': LG.unpaid_tax(acct.name, year), 'tax_summary': ts, 'facts': f,
            'ledger_notes': fills.notes(synced)}


async def gate(acct, amount: float, year=None) -> dict:
    """Live: evaluate a proposed harvest amount for `acct` against the current book."""
    inp = await _inputs(acct, year)
    out = evaluate(amount, equity=inp['equity'], basis=inp['basis'],
                   free_cash=inp['free_cash'], positions=inp['positions'],
                   tax_owed=inp['tax_owed'])
    out['tax_summary'] = inp['tax_summary']
    out['notes'] += [f'⚠️ tax ledger: {n}' for n in inp['ledger_notes']]
    return out


async def status(acct, year=None) -> dict:
    """Live: the snapshot with max_safe_harvest but no proposed amount (evaluate at $0)."""
    return await gate(acct, 0.0, year)


# ── pretty-print ────────────────────────────────────────────────────────────────
def render(result: dict) -> str:
    L = []
    L.append(f"  equity ${result['equity']:,.2f} · basis ${result['basis']:,.2f} · "
             f"harvestable ${result['harvestable_profit']:,.2f} · free cash ${result['free_cash']:,.2f} · "
             f"tax owed (est) ${result['tax_owed']:,.2f}")
    L.append(f"  → MAX SAFE HARVEST NOW: ${result['max_safe_harvest']:,.2f}  "
             f"(binding: check {result['binding']['n']} · {result['binding']['label']})")
    if result['amount'] > 0:
        mark = '✅' if result['allowed'] else '⛔'
        L.append(f"  {mark} {result['headline']}")
        for c in result['checks']:
            L.append(f"     {'✓' if c['passed'] else '✗'} check {c['n']} {c['label']:<14} "
                     f"cap ${c['cap']:,.2f}")
    for n in result['notes']:
        L.append(f"  {n}")
    L.append("  (rule-based gate — not financial advice; tax figures are ESTIMATES, not tax advice.)")
    return "\n".join(L)


# ── tiny CLI: python harvest.py <A|B> [amount]   |   <A|B> paid <tax year> <amount> ──
def main() -> None:
    import sys
    from accounts import get_account
    acct = get_account(sys.argv[1] if len(sys.argv) > 1 else 'B')
    if sys.argv[2:3] == ['paid']:
        if len(sys.argv) != 5:
            raise SystemExit('usage: harvest <account> paid <tax year> <amount>')
        row = LG.record_tax_paid(acct.name, sys.argv[3], sys.argv[4])
        print(f"  recorded: ${row['amount']:,.2f} of {row['tax_year']} tax paid, account {acct.name}")
        return
    amount = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
    res = asyncio.run(gate(acct, amount))
    print(f"\n=== Harvest safety gate · account {acct.name} ===")
    print(render(res))


if __name__ == '__main__':
    main()
