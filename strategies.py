"""
strategies.py — the buy and sell rules for every crypto strategy, and the label each coin carries.

The live agent and research/backtest_strategies.py both use THIS file, so what was tested is what
trades. None of these rules has a proven edge (see research/BACKTEST_strategies.md).

  MOMENTUM   today's rule (signals.py), unchanged: it also looks at the current, unfinished day
  the rest   use completed days only, which is how they were tested

If two strategies want the same coin, the first in LABELS gets it. The label is saved in Alpaca's
client_order_id on the buy, because the cloud runs keep no memory of their own. Alpaca refuses a
repeated id, so a strategy can't buy the same coin twice on one day's signal.
"""
from __future__ import annotations
import datetime as dt
import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

import config as C
import data as D
import regime as RG
from signals import add_features

LABELS = ('MOMENTUM', 'BREAKOUT', 'DIP', 'GRID', 'UNCLEAR', 'DOWNTREND')    # priority order
CASH, NO_DATA = 'CASH', 'NO DATA'


@dataclass(frozen=True)
class Rule:
    take: float | None = None      # sell at this gain
    exit_on: str | None = None     # or when this column of features() is true on a completed day
    sells: str = ''                # the same thing in words


RULES = {
    'MOMENTUM':  Rule(take=C.CRYPTO_TP_PCT, sells=f'+{C.CRYPTO_TP_PCT:.0%}'),
    'BREAKOUT':  Rule(take=0.30, sells='+30%'),
    'DIP':       Rule(exit_on='at_average', sells='back at the 20-day average'),
    'GRID':      Rule(exit_on='range_top', sells='top of the 20-day range'),
    'UNCLEAR':   Rule(take=0.10, sells='+10%'),
    'DOWNTREND': Rule(take=0.20, sells='+20%'),
}   # every one of them also sells at -CRYPTO_STOP_PCT


# ── the rules ────────────────────────────────────────────────
def features(df: pd.DataFrame) -> pd.DataFrame:
    """Every buy signal (one column per label), sell signal and market type, for every day."""
    f = add_features(df)
    c, n = f['close'], C.REGIME_RANGE_LOOKBACK
    warm = np.arange(len(f)) >= C.REGIME_MIN_BARS - 1
    up = f['EMA_fast'] > f['EMA_slow']
    conf = (0.5 + (f['EMA_fast'] - f['EMA_slow']).abs() / f['EMA_slow'] * 8).clip(upper=1)
    hi, lo = f['high'].rolling(n).max(), f['low'].rolling(n).min()
    pos = (c - lo) / (hi - lo + 1e-9)                                  # 0 = 20-day low, 1 = high
    adx, width = RG._adx(df), RG._bb_width(df, C.REGIME_BB_PERIOD)
    tight = width.rolling(C.REGIME_BB_LOOKBACK, min_periods=100).apply(
        lambda w: (w <= w[-1]).mean(), raw=True) <= C.REGIME_SQUEEZE_PCTILE
    trend, choppy = adx >= C.REGIME_ADX_TREND, adx < C.REGIME_ADX_CHOP
    dip = choppy & (f['RSI'] < C.REGIME_RSI_OVERSOLD) & (pos <= C.REGIME_RANGE_LOW_FRAC)
    f['regime'] = np.select(
        [~warm, trend & ~up, trend & up, choppy & tight, dip, choppy],
        ['unknown', 'downtrend', 'uptrend', 'squeeze', 'oversold_dip', 'calm_range'], 'transitional')

    f['MOMENTUM'] = warm & up & (f['RSI'] < C.RSI_BULL_MAX) & (conf >= C.MIN_CONFIDENCE)
    squeezed = (f['regime'] == 'squeeze').rolling(10, min_periods=1).max().astype(bool)
    f['BREAKOUT'] = warm & squeezed & (c > f['high'].shift().rolling(n).max())
    f['DIP'] = f['regime'] == 'oversold_dip'
    f['GRID'] = (f['regime'] == 'calm_range') & (pos <= 0.25)
    f['UNCLEAR'] = f['regime'] == 'transitional'
    f['DOWNTREND'] = (warm & ~up & (f['RSI'] >= C.REGIME_RSI_OVERSOLD)
                      & (f['RSI'].shift() < C.REGIME_RSI_OVERSOLD))
    f['at_average'], f['range_top'] = c >= c.rolling(n).mean(), pos >= 0.75
    return f


# ── reading the market now ───────────────────────────────────
def completed(df: pd.DataFrame, now: dt.datetime | None = None) -> pd.DataFrame:
    """Only days that are over (UTC). Empty if yesterday is missing: old prices must not trade."""
    today = pd.Timestamp((now or dt.datetime.now(dt.timezone.utc)).date())
    if df is None or df.empty:
        return pd.DataFrame()
    d = df.copy()
    d.index = pd.to_datetime(d.index).normalize()
    d = d[(d.index < today) & ~d.index.duplicated(keep='last')]
    return d if len(d) and d.index[-1] == today - pd.Timedelta(days=1) else pd.DataFrame()


@dataclass
class View:
    """What the completed days say about one coin."""
    pair: str
    regime: str = 'unknown'
    wants: tuple = ()              # labels whose buy rule is met, in priority order
    day: dt.date | None = None     # the completed day this is based on
    price: float = 0.0             # latest price (today's bar)
    ok: bool = False


def view(pair: str, now: dt.datetime | None = None) -> View:
    raw = D.fetch_bars(pair, 'crypto')
    d = completed(raw, now)
    if len(d) < C.REGIME_MIN_BARS:
        return View(pair)
    f = features(d).iloc[-1]
    return View(pair, f['regime'], tuple(l for l in LABELS if l != 'MOMENTUM' and bool(f[l])),
                d.index[-1].date(), float(raw['close'].iloc[-1]), True)


def extra_candidates(views: list, allowed: tuple, taken: set) -> list:
    """[(pair, signal, price)] for the strategies other than MOMENTUM, best priority first.
    `taken` holds the pairs MOMENTUM already wants."""
    out = []
    for v in views:
        label = next((l for l in v.wants if l in allowed), None)
        if label and v.pair not in taken:
            out.append((v.pair, {'direction': 'bull', 'confidence': 0.0, 'strategy': label,
                                 'day': v.day, 'reason': v.regime}, v.price))
    return sorted(out, key=lambda c: LABELS.index(c[1]['strategy']))


def sell_rule_met(label: str, pair: str, bought_on: dt.date | None) -> bool:
    """For strategies that sell on a daily rule: has a day completed SINCE the buy that says sell?"""
    column = RULES[label].exit_on
    if not column:
        return False
    d = completed(D.fetch_bars(pair, 'crypto'))
    if d.empty:
        print(f'  {pair}: no usable price data, so the {label} sell rule was not checked')
        return False
    try:
        days = features(d)[column]
    except Exception as e:             # never let this stop the run before the stops are checked
        print(f'  {pair}: {label} sell rule not checked — {type(e).__name__}: {e}')
        return False
    return bool(days[days.index > pd.Timestamp(bought_on)].any() if bought_on else days.iloc[-1])


# ── labels ───────────────────────────────────────────────────
_ID = re.compile(r'^rg-([A-Z]+)-([A-Z0-9]+)-(\d{8})(T\d{6})?$')


def order_id(label: str, pair: str, day: dt.date | None = None,
             now: dt.datetime | None = None) -> str:
    """MOMENTUM's id carries the time, so its behavior doesn't change. The others carry the signal
    day, so Alpaca itself refuses a second buy on the same signal."""
    coin = pair.replace('/', '').upper()
    if label == 'MOMENTUM' or day is None:
        return f'rg-{label}-{coin}-' + (now or dt.datetime.now(dt.timezone.utc)).strftime('%Y%m%dT%H%M%S')
    return f'rg-{label}-{coin}-{day:%Y%m%d}'


def read_id(text) -> tuple | None:
    """(label, day) from a client_order_id written by order_id(), else None."""
    m = _ID.match(str(text or ''))
    if not m or m[1] not in RULES:
        return None
    return m[1], dt.datetime.strptime(m[3], '%Y%m%d').date()
