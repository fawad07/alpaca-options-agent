"""
accounts.py — per-account config (v2, step 7b).

Each account is a full deployment profile: keys + which asset classes it trades +
its position cap + its universes. One codebase, two deployments:

  • Account A  = the V1 options-only agent (cap 5, 7-symbol universe, no crypto) —
                 keeps the pure options track record untouched.
  • Account B  = crypto only, cap 6, paper. The rehearsal for Account C.
  • Account C  = REAL MONEY, a copy of B's setup. Off unless every check in live_gate.py passes.

Which one a run uses is set by the DEPLOY_ACCOUNT env (default 'A'). Account B's keys
come from ALPACA_B_* env (set once you create the 2nd paper account).
"""
from __future__ import annotations
import os
from dataclasses import dataclass, replace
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
    ordering: str = 'confidence'      # 'universe' = V1 list-order fill; 'confidence' = strongest-first
    live: bool = False                # True only for the real-money account (C); see live_gate.py


# Account A — pinned to V1 behavior (do not change): options only, cap 5, 7 symbols. One exception, 2026-12-29:
# agent.py's one-position-per-symbol rule now really works for options, so A no longer piles into SPY and QQQ.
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
    # buys; coins it already holds keep its sell rule. Account C copies this list (owner's decision, same day):
    # see docs/ACCOUNT_C.md.
    strategies=('MOMENTUM', 'BREAKOUT', 'DIP', 'GRID', 'UNCLEAR', 'DOWNTREND'),
    ordering='confidence',
)

# Account C — REAL MONEY, and off by default. Same setup as B, so what B rehearses is what C runs, plus the
# protections in live_gate.py. Its keys come ONLY from ALPACA_LIVE_*; the paper keys never stand in.
ACCOUNT_C = replace(ACCOUNT_B, name='C', live=True,
                    api_key=os.getenv('ALPACA_LIVE_API_KEY', ''),
                    secret_key=os.getenv('ALPACA_LIVE_SECRET_KEY', ''))

ACCOUNTS = {'A': ACCOUNT_A, 'B': ACCOUNT_B, 'C': ACCOUNT_C}


def get_account(name: str) -> Account:
    """Look an account up by name, any letter case. An unknown name STOPS the command —
    it never falls through to a different account."""
    acct = ACCOUNTS.get(str(name).strip().upper())
    if acct is None:
        raise SystemExit(f"unknown account {name!r} (use {' or '.join(ACCOUNTS)})")
    return acct


def require_keys(acct: Account) -> None:
    """Refuse to connect with missing keys, or with keys that belong to another account."""
    if not acct.api_key or not acct.secret_key:
        prefix = {'A': 'ALPACA', 'C': 'ALPACA_LIVE'}.get(acct.name, f'ALPACA_{acct.name}')
        raise RuntimeError(f'account {acct.name} has no keys: set {prefix}_API_KEY and '
                           f'{prefix}_SECRET_KEY')
    for other in (ACCOUNT_A, *ACCOUNTS.values()):
        if acct.name != 'A' and other.name != acct.name and acct.api_key == other.api_key:
            raise RuntimeError(f"account {acct.name} is using account {other.name}'s API key; "
                               'each account needs its own')


def current_account() -> Account:
    """The account this deployment runs (DEPLOY_ACCOUNT env; default 'A')."""
    return get_account(os.getenv('DEPLOY_ACCOUNT') or 'A')


def default_account() -> Account:
    """Backward-compat alias used by mcp_session/server_params."""
    return current_account()
