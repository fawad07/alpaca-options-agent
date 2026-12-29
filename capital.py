"""
capital.py — withdrawal accounting for the cash-out tool.

ONE honest number governs everything:

    working_equity = actual_equity − cumulative_withdrawn

On a PAPER account the "withdrawn" cash physically stays (Alpaca exposes no transfer
tool), so we *account* for it as gone via a ledger. On a real account the same number
maps to a real wire, which has already left the equity, so nothing is subtracted
(paper=False). Sizing and P&L views call working_equity() so money you've taken
out is never re-traded.

Invisible at zero: with cumulative_withdrawn = 0, working_equity == actual_equity, so
importing/using this changes nothing until you actually record a withdrawal. Account A
is never withdrawn from, so A stays byte-identical to today.

State → cashout_state.json (per account).  Audit ledger → withdrawals.csv (A) /
withdrawals-<acct>.csv (others), append-only.

Design: docs/DESIGN_cashout.md
"""
from __future__ import annotations
import os, csv, json, math, datetime as dt
from zoneinfo import ZoneInfo
import config as C

_DIR = os.path.dirname(__file__)
STATE_PATH = os.path.join(_DIR, 'cashout_state.json')
_ET = ZoneInfo('America/New_York')


def _blank() -> dict:
    return {'withdrawn': 0.0, 'contributed': float(C.ACCOUNT_START)}


def load_state() -> dict:
    """What was put in and withdrawn, per account. No file yet means nothing recorded. A damaged file raises:
    it must never pass for "nothing withdrawn"."""
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH) as f:
            state = json.load(f)
        for entry in state.values():
            if not all(math.isfinite(float(v)) and float(v) >= 0
                       for v in (entry.get('withdrawn', 0), entry.get('contributed', 0))):
                raise ValueError('an amount is not a normal number')
    except Exception as e:
        raise RuntimeError(f'cashout_state.json is damaged ({type(e).__name__}: {str(e)[:80]}). '
                           'Restore it from git before trading or withdrawing') from e
    return state


def save_state(state: dict) -> None:
    """Replace the file in one step, so a crash can't leave it half-written."""
    tmp = STATE_PATH + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write('\n')
    os.replace(tmp, STATE_PATH)


def _acct(state: dict, name: str) -> dict:
    """Account entry with defaults filled in (never KeyErrors on a fresh/missing file)."""
    return {**_blank(), **(state.get(name) or {})}


def withdrawn(name: str) -> float:
    return float(_acct(load_state(), name)['withdrawn'])


def contributed(name: str) -> float:
    return float(_acct(load_state(), name)['contributed'])


def working_equity(name: str, actual_equity: float, paper: bool = True) -> float:
    """What the account may trade with. On paper, withdrawn cash is still in the equity, so it comes off here.
    On real money it has already left."""
    return max(0.0, float(actual_equity) - (withdrawn(name) if paper else 0.0))


def recorded(name: str) -> bool:
    """Has this account's own starting amount been written down?"""
    return bool((load_state().get(name) or {}).get('contributed'))


def true_return(name: str, actual_equity: float, paper: bool = True) -> float:
    """Lifetime return as a fraction (×100 for %), correct once money moves in or out.
    Real money: (equity + withdrawn − contributed) / contributed. On paper the withdrawn cash never left the
    account, so equity still includes it and it must not be added again."""
    st = _acct(load_state(), name)
    contrib = float(st['contributed']) or float(C.ACCOUNT_START)
    gone = 0.0 if paper else float(st['withdrawn'])
    return (float(actual_equity) + gone - contrib) / contrib


# ── ledger ───────────────────────────────────────────────────────────────────
LEDGER_FIELDS = ['timestamp_et', 'account', 'amount', 'sold', 'realized_gain',
                 'tax_rate', 'est_tax', 'after_tax', 'equity_before',
                 'cumulative_withdrawn', 'working_after', 'note']


def ledger_path(name: str) -> str:
    if name in ('A', 'default', ''):
        return os.path.join(_DIR, 'withdrawals.csv')
    safe = name.replace('/', '-')
    return os.path.join(_DIR, f'withdrawals-{safe}.csv')


def ledger(name: str) -> list:
    path = ledger_path(name)
    if not os.path.exists(path):
        return []
    try:
        return list(csv.DictReader(open(path)))
    except Exception:
        return []


def record_withdrawal(name: str, *, amount: float, sold: bool, realized_gain: float,
                      tax_rate: float, est_tax: float, after_tax: float,
                      equity_before: float, note: str = '') -> dict:
    """Append one ledger row and bump cumulative_withdrawn. Returns the new account state.
    The ONLY function that mutates state — called on an explicit, confirmed withdrawal."""
    state = load_state()
    acct = _acct(state, name)
    acct['withdrawn'] = round(float(acct['withdrawn']) + float(amount), 2)
    state[name] = acct
    save_state(state)
    ts = dt.datetime.now(_ET).strftime('%Y-%m-%d %H:%M ET')
    row = {'timestamp_et': ts, 'account': name, 'amount': round(float(amount), 2),
           'sold': 'yes' if sold else 'no', 'realized_gain': round(float(realized_gain), 2),
           'tax_rate': tax_rate, 'est_tax': round(float(est_tax), 2),
           'after_tax': round(float(after_tax), 2), 'equity_before': round(float(equity_before), 2),
           'cumulative_withdrawn': acct['withdrawn'],
           'working_after': round(float(equity_before) - acct['withdrawn'], 2), 'note': note}
    path = ledger_path(name)
    is_new = not os.path.exists(path)
    with open(path, 'a', newline='') as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        if is_new:
            w.writeheader()
        w.writerow(row)
    return acct
