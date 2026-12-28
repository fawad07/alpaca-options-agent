"""
live_gate.py — everything that stands between this bot and REAL MONEY (Account C).

Accounts A and B are paper and nothing here can change that. Account C trades real money only when ALL
of these are true at once, each set by the owner by hand:

  DEPLOY_ACCOUNT=C          this run is for C
  ENABLE_LIVE_C=1           the live switch
  LIVE_C_CONFIRM=LIVE-C     the typed confirmation
  ALPACA_LIVE_API_KEY and ALPACA_LIVE_SECRET_KEY    C's own keys (paper keys never stand in)

Switch off: C uses Alpaca's paper site, so it can be rehearsed with keys from a paper account.
Switch on but something missing: C refuses to connect.
Emergency stop: KILL_LIVE_C=1, or a file named KILL_LIVE_C in the repo. C then does nothing at all; the stop
orders already at Alpaca keep working. See docs/ACCOUNT_C.md.
"""
from __future__ import annotations
import math, os
from pathlib import Path

CONFIRM = 'LIVE-C'
KILL_FILE = Path(__file__).parent / 'KILL_LIVE_C'


def killed() -> bool:
    """Any value except an explicit "no" counts, so a typo stops C rather than letting it run."""
    return os.getenv('KILL_LIVE_C', '').strip().lower() not in ('', '0', 'false', 'no', 'off') or KILL_FILE.exists()


def switch_on() -> bool:
    return os.getenv('ENABLE_LIVE_C', '').strip() == '1'


def use_real_money(acct) -> bool:
    """The only place that can answer yes. Raises if C should not connect at all."""
    if not acct.live:
        return False
    if killed():
        raise RuntimeError(f'account {acct.name}: emergency stop is on (KILL_LIVE_C)')
    if not switch_on():
        return False
    missing = [f'{name}={want}' for name, want in (('DEPLOY_ACCOUNT', acct.name), ('LIVE_C_CONFIRM', CONFIRM))
               if os.getenv(name, '').strip() != want]
    if missing:
        raise RuntimeError(f"account {acct.name}: the live switch is on but this is not set: {', '.join(missing)}")
    return True


def check_account(acct, info: dict) -> None:
    """Ask Alpaca which kind of account this is (paper numbers start with 'PA') and refuse a mismatch."""
    if not acct.live:
        return
    number = str(info.get('account_number') or '')
    if not number:
        raise RuntimeError(f'account {acct.name}: Alpaca gave no account number, so nothing was traded')
    if number.startswith('PA') == use_real_money(acct):
        kind = 'a paper' if number.startswith('PA') else 'a REAL MONEY'
        raise RuntimeError(f'account {acct.name}: Alpaca says this is {kind} account, which does not match the live switch')


def limits() -> tuple[float, float]:
    """(most dollars per buy, most dollars of buys per day). A bad value stops the run."""
    out = []
    for name, default in (('LIVE_C_MAX_NOTIONAL_PER_TRADE', 100), ('LIVE_C_MAX_DAILY_SPEND', 300)):
        text = os.getenv(name, '').strip()                 # the cloud passes an unset setting as ''
        try:
            value = float(text or default)
        except ValueError:
            value = math.nan
        if not (math.isfinite(value) and value > 0):
            raise RuntimeError(f'{name}={text!r} is not a dollar amount above zero')
        out.append(value)
    return out[0], out[1]
