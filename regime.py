"""
regime.py — market-regime classifier + strategy selector for the crypto arm.

WHAT IT IS
  A small, honest decision layer. Each run it reads the current market regime for a
  symbol and picks the ONE strategy that fits it. It only *decides, explains, and logs*
  — whether the chosen strategy may actually place a live order is a SEPARATE gate
  (config.REGIME_EXEC), so an unvalidated strategy can be announced without ever
  polluting the live (paper) track record.

HONEST-MODE PROPERTIES
  • Pure & deterministic: the same bars always produce the same regime (no randomness,
    no hidden model, no discretion). Every decision is replayable from the log.
  • Frozen thresholds: all cutoffs live in config and are stamped into every logged
    decision as THRESHOLDS_VERSION, so they can't be quietly tuned in hindsight.
  • Safety-first ordering: the downtrend check runs FIRST, so the bot can never
    rationalise buying a dip inside a falling market (the mistake the regime backtest
    already punished — see research/backtest_regimes.py).

REGIMES (checked in priority order)
  1 DOWNTREND     ADX>=TREND & EMA_fast<EMA_slow        -> DEFENSIVE      (hold cash, no new entry)
  2 UPTREND       ADX>=TREND & EMA_fast>EMA_slow        -> MOMENTUM       (the live, backtested rule)
  3 SQUEEZE       range + band-width in bottom pctile   -> BREAKOUT       (arm; buy only on range-high break)
  4 OVERSOLD_DIP  range + RSI<OVERSOLD & near range low -> MEAN_REVERSION (buy the dip for the bounce)
  5 CALM_RANGE    range, otherwise                      -> GRID           (ladder buys low / sells high)
  0 TRANSITIONAL  ADX between CHOP and TREND (unclear)  -> DCA_HOLD       (defined do-nothing default)
  - UNKNOWN       not enough data yet                   -> DCA_HOLD

This module is import-safe and never raises on bad data (callers still wrap it).
"""
from __future__ import annotations
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime

import pandas as pd

import config as C
from signals import add_features


# ── strategy constants (stable strings used in logs + Discord) ───────────────
MOMENTUM       = 'momentum'
MEAN_REVERSION = 'mean_reversion'
BREAKOUT       = 'breakout'
GRID           = 'grid'
DCA_HOLD       = 'dca_hold'
DEFENSIVE      = 'defensive'

_EMOJI = {
    MOMENTUM: '📈', MEAN_REVERSION: '🔄', BREAKOUT: '🚀',
    GRID: '🪜', DCA_HOLD: '🟰', DEFENSIVE: '🛡️',
}


@dataclass
class RegimeDecision:
    symbol: str
    regime: str
    strategy: str
    reason: str
    readings: dict = field(default_factory=dict)
    thresholds_version: str = C.REGIME_THRESHOLDS_VERSION

    @property
    def emoji(self) -> str:
        return _EMOJI.get(self.strategy, '•')

    def exec_enabled(self) -> bool:
        """Is this strategy allowed to place a LIVE order right now?"""
        return bool(C.REGIME_EXEC.get(self.strategy, False))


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
    """Return the regime + chosen strategy for the latest bar of `df` (daily OHLC)."""
    if df is None or len(df) < C.REGIME_MIN_BARS:
        n = 0 if df is None else len(df)
        return RegimeDecision(symbol, 'unknown', DCA_HOLD,
                              f'warming up ({n}/{C.REGIME_MIN_BARS} bars)', {})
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
        return RegimeDecision(symbol, 'unknown', DCA_HOLD, f'indicator error: {type(e).__name__}', {})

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

    # priority-ordered decision tree — safety (downtrend) first
    if trending and not up:
        return RegimeDecision(symbol, 'downtrend', DEFENSIVE,
                              f'strong downtrend (ADX {adx:.0f}, EMA_fast<EMA_slow) — hold cash, no knife-catching', readings)
    if trending and up:
        return RegimeDecision(symbol, 'uptrend', MOMENTUM,
                              f'strong uptrend (ADX {adx:.0f}, EMA_fast>EMA_slow) — ride strength', readings)
    if choppy and squeeze:
        return RegimeDecision(symbol, 'squeeze', BREAKOUT,
                              f'low-vol coil (band-width in bottom {C.REGIME_SQUEEZE_PCTILE:.0%}, ADX {adx:.0f}) — arm breakout', readings)
    if choppy and oversold and near_low:
        return RegimeDecision(symbol, 'oversold_dip', MEAN_REVERSION,
                              f'oversold in a range (RSI {rsi:.0f}, near range low) — buy the dip', readings)
    if choppy:
        return RegimeDecision(symbol, 'calm_range', GRID,
                              f'calm range (ADX {adx:.0f}, mid-range) — grid the chop', readings)
    return RegimeDecision(symbol, 'transitional', DCA_HOLD,
                          f'no clean regime (ADX {adx:.0f} between {C.REGIME_ADX_CHOP}-{C.REGIME_ADX_TREND}) — default hold', readings)


# ── change detection (so Discord only pings when the regime FLIPS) ───────────
def _state_path():
    return C.LOG_DIR / 'regime_state.json'


def _load_state() -> dict:
    try:
        return json.loads(_state_path().read_text())
    except Exception:
        return {}


def detect_change(account: str, dec: RegimeDecision) -> tuple[bool, str | None]:
    """Compare this symbol's regime to the last one seen; persist the new one.
    Returns (changed, previous_regime). First sighting counts as a change."""
    C.LOG_DIR.mkdir(exist_ok=True)
    state = _load_state()
    key = f'{account}:{dec.symbol}'
    prev = state.get(key)
    changed = (prev != dec.regime)
    if changed:
        state[key] = dec.regime
        try:
            _state_path().write_text(json.dumps(state, indent=2))
        except Exception:
            pass
    return changed, prev


# ── logging (append one structured record per symbol per run) ────────────────
def log_decision(account: str, dec: RegimeDecision, *, changed: bool, prev: str | None,
                 mode: str, acted: bool = False, note: str = '') -> None:
    """Append one JSON line to logs/regime-<account>.jsonl — the honest, replayable trail."""
    C.LOG_DIR.mkdir(exist_ok=True)
    exec_on = dec.exec_enabled()
    if dec.strategy in ('grid', 'dca_hold'):
        exec_state = 'not-implemented-v1'
    elif dec.strategy == DEFENSIVE:
        exec_state = 'no-entry-by-design'
    else:
        exec_state = 'enabled' if exec_on else 'announce-only (pending backtest)'
    rec = {
        'ts': datetime.now().isoformat(timespec='seconds'),
        'account': account, 'symbol': dec.symbol, 'mode': mode,
        'regime': dec.regime, 'regime_prev': prev, 'changed': changed,
        'strategy': dec.strategy, 'exec': exec_state, 'acted': acted,
        'reason': dec.reason, 'readings': dec.readings,
        'thresholds_version': dec.thresholds_version,
    }
    if note:
        rec['note'] = note
    path = C.LOG_DIR / f'regime-{account}.jsonl'
    with open(path, 'a') as f:
        f.write(json.dumps(rec) + '\n')


def discord_line(dec: RegimeDecision, prev: str | None) -> str:
    """One compact human line for a regime-change Discord ping."""
    r = dec.readings
    tag = '' if dec.exec_enabled() or dec.strategy == DEFENSIVE else '  _(decision-only)_'
    if dec.strategy in ('grid', 'dca_hold'):
        tag = '  _(decision-only)_'
    return (f"`{dec.symbol}`  {prev or '—'} → **{dec.regime}**  "
            f"{dec.emoji} **{dec.strategy}**{tag}\n"
            f"   ADX {r.get('adx')} · RSI {r.get('rsi')} · range-pos {r.get('range_pos')} — {dec.reason}")


__all__ = ['RegimeDecision', 'classify', 'detect_change', 'log_decision', 'discord_line',
           'MOMENTUM', 'MEAN_REVERSION', 'BREAKOUT', 'GRID', 'DCA_HOLD', 'DEFENSIVE']
