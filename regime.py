"""
regime.py — names the type of market a coin is in. It decides nothing and trades nothing:
strategies.py holds the buy and sell rules.

Pure and repeatable: the same prices always give the same answer, and every cutoff is in config.py
and stamped into each log line. Checked in this order:

  downtrend     ADX >= 25 and the 20-day average below the 50-day
  uptrend       ADX >= 25 and the 20-day average above the 50-day
  squeeze       ADX < 20 and the price bands unusually tight
  oversold_dip  ADX < 20, RSI < 30, near the bottom of the 20-day range
  calm_range    ADX < 20, otherwise
  transitional  ADX from 20 up to 25 (no clear type)
  unknown       not enough data yet
"""
from __future__ import annotations
import json, os
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

import config as C
from signals import add_features

_DIR = os.path.dirname(os.path.abspath(__file__))


@dataclass
class RegimeDecision:
    symbol: str
    regime: str
    reason: str
    readings: dict = field(default_factory=dict)


# ── indicators (computed here so signals.py / account A stay untouched) ──────
def _adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder's ADX (trend STRENGTH, 0–100; direction-agnostic)."""
    h, l, c = df['high'], df['low'], df['close']
    up, dn = h.diff(), -l.diff()
    plus_dm  = up.where((up > dn) & (up > 0), 0.0)
    minus_dm = dn.where((dn > up) & (dn > 0), 0.0)
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False).mean()
    plus_di  = 100 * plus_dm.ewm(alpha=1 / period, adjust=False).mean() / (atr + 1e-9)
    minus_di = 100 * minus_dm.ewm(alpha=1 / period, adjust=False).mean() / (atr + 1e-9)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di + 1e-9)
    return dx.ewm(alpha=1 / period, adjust=False).mean()


def _bb_width(df: pd.DataFrame, period: int) -> pd.Series:
    """Bollinger band width as a fraction of price: (upper − lower) / mid = 4·std/mid."""
    c = df['close']
    mid = c.rolling(period).mean()
    sd = c.rolling(period).std()
    return (4 * sd) / (mid + 1e-9)


# ── the classifier ───────────────────────────────────────────────────────────
def classify(df: pd.DataFrame, symbol: str = '') -> RegimeDecision:
    """Return the market type for the latest bar of `df` (daily OHLC)."""
    if df is None or len(df) < C.REGIME_MIN_BARS:
        n = 0 if df is None else len(df)
        return RegimeDecision(symbol, 'unknown', f'warming up ({n}/{C.REGIME_MIN_BARS} bars)', {})
    try:
        feat = add_features(df)
        price   = float(df['close'].iloc[-1])
        ema_f   = float(feat['EMA_fast'].iloc[-1])
        ema_s   = float(feat['EMA_slow'].iloc[-1])
        rsi     = float(feat['RSI'].iloc[-1])
        adx     = float(_adx(df).iloc[-1])

        width   = _bb_width(df, C.REGIME_BB_PERIOD)
        cur_w   = float(width.iloc[-1])
        w_tail  = width.iloc[-min(len(width), C.REGIME_BB_LOOKBACK):].dropna()
        w_pct   = float((w_tail <= cur_w).mean()) if len(w_tail) else 1.0  # 0=tightest .. 1=widest

        n = C.REGIME_RANGE_LOOKBACK
        hi = float(df['high'].rolling(n).max().iloc[-1])
        lo = float(df['low'].rolling(n).min().iloc[-1])
        range_pos = (price - lo) / (hi - lo + 1e-9)                        # 0=at low .. 1=at high
    except Exception as e:  # never let a data quirk break a run
        return RegimeDecision(symbol, 'unknown', f'indicator error: {type(e).__name__}', {})

    readings = {
        'price': round(price, 2), 'adx': round(adx, 1), 'rsi': round(rsi, 1),
        'ema_gap_pct': round((ema_f - ema_s) / ema_s * 100, 2),
        'bb_width': round(cur_w, 4), 'bb_width_pctile': round(w_pct, 2),
        'range_pos': round(range_pos, 2),
    }

    up        = ema_f > ema_s
    trending  = adx >= C.REGIME_ADX_TREND
    choppy    = adx < C.REGIME_ADX_CHOP
    squeeze   = w_pct <= C.REGIME_SQUEEZE_PCTILE
    near_low  = range_pos <= C.REGIME_RANGE_LOW_FRAC
    oversold  = rsi < C.REGIME_RSI_OVERSOLD

    # checked in priority order
    if trending and not up:
        return RegimeDecision(symbol, 'downtrend', f'strong downtrend (ADX {adx:.0f}, EMA_fast<EMA_slow)', readings)
    if trending and up:
        return RegimeDecision(symbol, 'uptrend', f'strong uptrend (ADX {adx:.0f}, EMA_fast>EMA_slow)', readings)
    if choppy and squeeze:
        return RegimeDecision(symbol, 'squeeze', f'low-vol coil (band-width in bottom {C.REGIME_SQUEEZE_PCTILE:.0%}, ADX {adx:.0f})', readings)
    if choppy and oversold and near_low:
        return RegimeDecision(symbol, 'oversold_dip', f'oversold in a range (RSI {rsi:.0f}, near range low)', readings)
    if choppy:
        return RegimeDecision(symbol, 'calm_range', f'calm range (ADX {adx:.0f})', readings)
    return RegimeDecision(symbol, 'transitional', f'no clean regime (ADX {adx:.0f} between {C.REGIME_ADX_CHOP}-{C.REGIME_ADX_TREND})', readings)


# ── change detection (so Discord hears about a change once) ──────────────────
def _state_path(account: str) -> str:
    """In the repo root, not logs/: the cloud run commits it, or every run would look like a change."""
    return os.path.join(_DIR, f'regime-state-{account}.json')


def detect_change(account: str, symbol: str, regime: str) -> tuple[bool, str | None]:
    """Compare with the last market type saved for this coin, then save the new one."""
    path = _state_path(account)
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    prev = state.get(symbol)
    if prev != regime:
        state[symbol] = regime
        with open(path, 'w') as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write('\n')
    return prev != regime, prev


def log_decision(account: str, symbol: str, regime: str, prev: str | None, doing: str) -> None:
    """Append one line to logs/regime-<account>.jsonl (local only)."""
    C.LOG_DIR.mkdir(exist_ok=True)
    with open(C.LOG_DIR / f'regime-{account}.jsonl', 'a') as f:
        f.write(json.dumps({'ts': datetime.now().isoformat(timespec='seconds'), 'account': account,
                            'symbol': symbol, 'regime': regime, 'regime_prev': prev, 'doing': doing,
                            'thresholds_version': C.REGIME_THRESHOLDS_VERSION}) + '\n')
