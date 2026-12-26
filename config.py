"""
config.py — Single source of settings for the Alpaca options agent.
Credentials come from a .env file (never hardcoded). See .env.example.
"""
from __future__ import annotations
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / '.env')
except Exception:
    pass   # dotenv optional; env vars still work

# ── MODE ──────────────────────────────────────────────────────
# DRY_RUN    : compute signals + intended option trades, print them, place NOTHING.
#              Runs with zero setup (no Alpaca account needed). Use this to build/test.
# LIVE_PAPER : place real orders on your Alpaca PAPER account ($100k competition account).
#              NEVER a real-money account — this agent is paper-only by design.
MODE = os.getenv('AGENT_MODE', 'DRY_RUN').upper()

# ── ALPACA (paper) ────────────────────────────────────────────
ALPACA_API_KEY    = os.getenv('ALPACA_API_KEY', '')
ALPACA_SECRET_KEY = os.getenv('ALPACA_SECRET_KEY', '')
ALPACA_PAPER_URL  = 'https://paper-api.alpaca.markets'

# ── UNIVERSE — liquid, optionable US underlyings ──────────────
UNIVERSE = ['SPY', 'QQQ', 'AAPL', 'MSFT', 'NVDA', 'AMZN', 'TSLA', 'GOOGL']

# ── ACCOUNT ───────────────────────────────────────────────────
ACCOUNT_START = 100_000.0   # competition starting balance

# ── RISK GATES (judges explicitly want these) ────────────────
MAX_RISK_PER_TRADE_PCT = 0.02    # never risk >2% of equity on one option trade
MAX_CONCURRENT         = 6       # at most 6 open positions at once (options + crypto combined)
DAILY_LOSS_LIMIT_PCT   = 0.05    # stop opening new trades if down >5% on the day
DEFINED_RISK_ONLY      = True    # only BUY options (long calls/puts) — never sell naked
MIN_DTE                = 14      # days-to-expiry floor (avoid gamma/theta cliff)
MAX_DTE                = 60      # days-to-expiry ceiling
TAKE_PROFIT_PCT        = 0.50    # close a winning option at +50% of premium
STOP_LOSS_PCT          = 0.50    # close a losing option at -50% of premium
CLOSE_BEFORE_EXPIRY_DAYS = 2     # force-close any option with <= this many days to expiry,
                                 # regardless of P&L — never let it expire into auto-exercise
                                 # (which turns an ITM option into 100 shares of stock)

# ── CRYPTO (v2 — spot, long-only) ─────────────────────────────
# Numbers from the WS1 backtest robust range (stop 12–20% / TP 25–40%); mid-plateau.
# Broker holds the stop (Alpaca crypto supports a standalone stop order, not a bracket).
CRYPTO_UNIVERSE          = ['BTC/USD', 'ETH/USD', 'SOL/USD', 'LTC/USD']
CRYPTO_STOP_PCT          = 0.15    # broker stop distance below entry
CRYPTO_TP_PCT            = 0.30    # take-profit distance above entry (agent-managed — no OCO on crypto)
CRYPTO_MAX_NOTIONAL_PCT  = 0.15    # cap one coin's notional vs equity
CRYPTO_STOP_LIMIT_BUFFER = 0.02    # stop_limit's limit sits this far below the stop (crypto = stop_limit, not stop)

# ── SIGNAL PARAMS ─────────────────────────────────────────────
EMA_FAST      = 20
EMA_SLOW      = 50
RSI_PERIOD    = 14
RSI_BULL_MAX  = 72     # don't chase overbought
RSI_BEAR_MIN  = 28     # don't chase oversold
MIN_CONFIDENCE = 0.55  # skip weak signals

# ── CASH-OUT / WITHDRAW (rehearsal tool — see docs/DESIGN_cashout.md) ──────────
# A dashboard/CLI tool to practice withdrawing money from a PAPER account the way you
# would on a real one. OFF by default; the agent and the A-vs-B research are untouched
# until you turn it on AND actually record a withdrawal. Shows facts + an estimated tax;
# never a "safe/unsafe" verdict and never real tax advice.
ENABLE_CASHOUT = os.getenv('ENABLE_CASHOUT', '') == '1'

# Default ASSUMED tax rate for the rehearsal — editable in the UI and via CASHOUT_TAX_RATE.
# Why 24%: Account B trades crypto actively (positions held days, not a year), so every
# gain is SHORT-TERM and taxed as ORDINARY INCOME federally — not the lower long-term rate.
# 24% is a realistic mid federal bracket for an individual; your real number = your federal
# bracket (10/12/22/24/32/35/37%) PLUS your state income tax (0% in TX/FL/WA/NV … up to
# ~13% in CA). This single default is a starting point, clearly labelled an assumption —
# set it to match your own bracket + state. It is NOT tax advice.
CASHOUT_TAX_RATE_DEFAULT = float(os.getenv('CASHOUT_TAX_RATE', '0.24'))

# State income-tax component for the harvest tax ESTIMATE (ledger.py). Default 6% is the
# GENERIC placeholder — the average top-marginal ordinary rate across the 42 US jurisdictions
# that tax ordinary income (range 2.50%–13.30%), chosen so the owner's actual state is never
# needed/stored. It errs on the over-reserve (safe) side for most filers. Replace with your own
# state's rate for precision. See docs/DESIGN_harvest.md Decision 4. NOT tax advice.
STATE_TAX_RATE = float(os.getenv('STATE_TAX_RATE', '0.06'))
# Long-term federal rate assumption (held > 1 year → 0/15/20%). The strategy holds days–weeks,
# so ~everything is short-term; this only applies to a rare long-held lot. 15% = mid LT bracket.
LT_TAX_RATE = float(os.getenv('LT_TAX_RATE', '0.15'))
# Combined short-term reserve default = 24% federal + 6% state = 30% (see DESIGN_harvest.md).
# Harvest tax ledger (ledger.py): each run, mirror the broker book into the lot/disposal tax
# trail so every buy & sell (incl. a broker stop that fills between runs) is Form 8949-logged.
# Crypto accounts only — Account A (options) is never touched. Ledger-only: writes CSVs, never
# changes a trade or moves money. ON by default (the paper-B rehearsal needs it); set
# HARVEST_LEDGER=0 to disable. Deposits (basis) are recorded by hand (simulated drips).
HARVEST_LEDGER = os.getenv('HARVEST_LEDGER', '1') != '0'
# Safety-gate knobs (harvest.py — Decision 2). Cushion is a PERCENTAGE of basis so it scales
# as deposits grow; floor is a small absolute seatbelt for the early small-account phase.
HARVEST_CUSHION_PCT = float(os.getenv('HARVEST_CUSHION_PCT', '0.30'))   # keep equity >= 1.30x basis
HARVEST_FLOOR = float(os.getenv('HARVEST_FLOOR', '500'))                # keep equity >= this
HARVEST_MIN_USEFUL = float(os.getenv('HARVEST_MIN_USEFUL', '50'))       # advisory rail minimum
HARVEST_WALLET_FEE_PCT = float(os.getenv('HARVEST_WALLET_FEE_PCT', '0.005'))  # ~0.5% crypto-wallet fee
# Destination ledger (destinations.py — Decision 3). Only these coins are withdrawable to a
# wallet (Alpaca: BTC/ETH/ERC-20) — SOL/LTC can't be a wallet destination (→ bank rail). The
# default split divides an approved harvest bank/wallet when a wallet destination exists.
HARVEST_WALLET_COINS = tuple(c.strip().upper() for c in
                             os.getenv('HARVEST_WALLET_COINS', 'BTC,ETH').split(',') if c.strip())
HARVEST_DEFAULT_BANK_FRAC = float(os.getenv('HARVEST_DEFAULT_BANK_FRAC', '0.5'))  # default bank share

# ── REGIME SWITCHER (opt-in observation layer — see docs/DESIGN_regime.md) ─────
# A decision layer that reads the market regime each run and picks the strategy that
# fits it (momentum / mean-reversion / breakout / grid / defensive). OFF by default:
# with REGIME_ENABLE unset the agent is byte-identical to before (nothing classified,
# nothing logged, no Discord). When ON it ONLY decides + logs + pings Discord on a
# regime CHANGE — it does not change what trades, except that MOMENTUM (the one
# backtested, live rule) stays the executor. The other strategies are announced and
# logged but will not place a live order until each is backtested AND its own exec
# flag is set — so an unvalidated strategy can never silently pollute B's track record.
REGIME_ENABLE = os.getenv('REGIME_ENABLE', '') == '1'

# Frozen, version-stamped thresholds. Pick them ONCE, in advance, and stamp the version
# into every logged decision — so they can never be quietly tuned in hindsight (the #1
# overfitting risk of a multi-strategy switcher). Bump the version string if you change any.
REGIME_THRESHOLDS_VERSION = 'v1-2026-12-23'
REGIME_ADX_TREND     = 25     # ADX >= this → a real trend (momentum or defensive)
REGIME_ADX_CHOP      = 20     # ADX <  this → no trend (range: breakout / mean-rev / grid)
REGIME_RSI_OVERSOLD  = 30     # RSI < this (in a range, near the low) → oversold dip
REGIME_RANGE_LOOKBACK = 20    # bars used to locate price within its recent range
REGIME_RANGE_LOW_FRAC = 0.35  # "near the low" = bottom 35% of the range
REGIME_BB_PERIOD     = 20     # Bollinger-band window
REGIME_BB_LOOKBACK   = 120    # bars used to rank how tight the bands are now
REGIME_SQUEEZE_PCTILE = 0.15  # band-width in the bottom 15% of that window → squeeze/coiling
REGIME_MIN_BARS      = 130    # need this many daily bars before classifying (EMA50+ADX+BB warmup)

# Per-strategy LIVE-EXECUTION switches. Momentum is the only backtested rule, so it is the
# only executor by default. Turn another on ONLY after you've backtested it (env flags below).
# Grid and DCA need different order mechanics than a single long entry, so they stay
# decision-only in v1 regardless of the flag (clearly logged as 'exec: not-implemented-v1').
REGIME_EXEC = {
    'momentum':       True,
    'mean_reversion': os.getenv('REGIME_EXEC_MEANREV',  '') == '1',
    'breakout':       os.getenv('REGIME_EXEC_BREAKOUT', '') == '1',
    'grid':           False,   # v1: announce-only (multi-order ladder not implemented)
    'dca_hold':       False,   # v1: announce-only (periodic fixed-notional buy not implemented)
    'defensive':      False,   # never enters by definition (hold cash / protect)
}

# ── FILES ─────────────────────────────────────────────────────
LOG_DIR   = Path(__file__).parent / 'logs'
TRADE_LOG = LOG_DIR / 'trades.jsonl'
