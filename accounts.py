"""
accounts.py — per-account config (v2, step 7b).

Each account is a full deployment profile: keys + which asset classes it trades +
its position cap + its universes. One codebase, two deployments:

  • Account A  = the V1 options-only agent (cap 5, 7-symbol universe, no crypto) —
                 keeps the pure options track record untouched.
  • Account B  = the experimental combined agent (cap 6, options + crypto).

Which one a run uses is set by the DEPLOY_ACCOUNT env (default 'A'). Account B's keys
come from ALPACA_B_* env (set once you create the 2nd paper account).
"""
from __future__ import annotations
import os
from dataclasses import dataclass
import config as C


@dataclass(frozen=True)
class Account:
    name: str
    api_key: str
    secret_key: str
    asset_classes: tuple = ('option',)
    max_concurrent: int = 5
    option_universe: tuple = ()
    crypto_universe: tuple = ()
    strategies: tuple = ('MOMENTUM',) # crypto strategies allowed to BUY (see strategies.py). Anything
                                      # beyond today's rule must be switched on per account.
    daily_loss_stop: bool = False     # no new buys once down DAILY_LOSS_LIMIT_PCT since the last close
    ordering: str = 'confidence'      # 'universe' = V1 list-order fill; 'confidence' = strongest-first


# Account A — pinned to V1 behavior (do not change): options only, cap 5, 7 symbols.
ACCOUNT_A = Account(
    name='A',
    api_key=C.ALPACA_API_KEY,
    secret_key=C.ALPACA_SECRET_KEY,
    asset_classes=('option',),
    max_concurrent=5,
    option_universe=('SPY', 'QQQ', 'AAPL', 'MSFT', 'NVDA', 'AMZN', 'TSLA'),
    crypto_universe=(),
    ordering='universe',              # keep A byte-identical to V1 (list-order fill)
)

# Account B — CRYPTO-ONLY (since 2026-11-27), cap 6, the 4 coins. Repurposed as the live-running
# PAPER MIRROR of the future live crypto Account C: same crypto-only strategy and 6 slots, so by
# the time C is funded there's a real track record of exactly what it does. Was options+crypto
# until 2026-11-27 (that ended the original A-vs-B options comparison — a deliberate choice).
# Legacy options held at the switch are auto-liquidated by the agent at the next market open.
# Keys come ONLY from ALPACA_B_*. They never fall back to account A's: a missing key must stop
# a B command, not quietly point it at A's positions.
ACCOUNT_B = Account(
    name='B',
    api_key=os.getenv('ALPACA_B_API_KEY', ''),
    secret_key=os.getenv('ALPACA_B_SECRET_KEY', ''),
    asset_classes=('crypto',),
    max_concurrent=6,
    option_universe=(),
    crypto_universe=('BTC/USD', 'ETH/USD', 'PAXG/USD', 'LINK/USD'),  # 2026-12-28: PAXG (gold) replaced SOL, LINK replaced LTC
    # All strategies on (2026-12-28, owner's decision: it's paper money). Remove a name to stop its new
    # buys; coins it already holds keep its sell rule. NOT for the real-money account: see
    # docs/superpowers/specs/2026-12-28-b-all-strategies-design.md.
    strategies=('MOMENTUM', 'BREAKOUT', 'DIP', 'GRID', 'UNCLEAR', 'DOWNTREND'),
    daily_loss_stop=True,
    ordering='confidence',
)

ACCOUNTS = {'A': ACCOUNT_A, 'B': ACCOUNT_B}


def get_account(name: str) -> Account:
    """Look an account up by name, any letter case. An unknown name STOPS the command —
    it never falls through to a different account."""
    acct = ACCOUNTS.get(str(name).strip().upper())
    if acct is None:
        raise SystemExit(f"unknown account {name!r} (use {' or '.join(ACCOUNTS)})")
    return acct


def require_keys(acct: Account) -> None:
    """Refuse to connect with missing keys, or with B pointed at A's keys."""
    if not acct.api_key or not acct.secret_key:
        prefix = 'ALPACA' if acct.name == 'A' else f'ALPACA_{acct.name}'
        raise RuntimeError(f'account {acct.name} has no keys: set {prefix}_API_KEY and '
                           f'{prefix}_SECRET_KEY')
    if acct.name != 'A' and acct.api_key == ACCOUNT_A.api_key:
        raise RuntimeError(f"account {acct.name} is using account A's API key; "
                           'each account needs its own')


def current_account() -> Account:
    """The account this deployment runs (DEPLOY_ACCOUNT env; default 'A')."""
    return get_account(os.getenv('DEPLOY_ACCOUNT') or 'A')


def default_account() -> Account:
    """Backward-compat alias used by mcp_session/server_params."""
    return current_account()
