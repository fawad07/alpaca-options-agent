"""
backtest_regimes.py — multi-regime strategy-selection backtest for the crypto arm.

Companion to PAPER_A_vs_B.md §10. Answers "why long-only momentum?" by running three
*executable-or-hypothetical* candidate strategies over the FULL daily history of the four
coins (2016-01-01 -> today, true daily bars), split into market regimes:

  (1) momentum-long  = the live rule (EMA20>EMA50, RSI<72, conf>=MIN_CONFIDENCE) -> BUY     [what B does]
  (2) dip-long       = mean-reversion "buy the dip" (RSI < 30)                   -> BUY
  (3) trend-short    = short the downtrend (EMA20<EMA50, RSI>28, conf>=MIN)       -> SHORT   [Alpaca CANNOT do this]

Same fee/slippage and signal math as backtest_crypto.py. Honest, not an edge claim: strategy
selection is about regime-appropriateness and executability, not alpha (buy&hold beats all of
them long-run and is shown for context).

Writes:   research/img/crypto_regime_returns.png, research/img/crypto_equity_curves.png
Run:      .venv/bin/python research/backtest_regimes.py
Requires: matplotlib (figure generation only; NOT a bot runtime dependency).
"""
from __future__ import annotations
import os, sys, time, requests
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config as C
from signals import add_features

OUT = os.path.join(os.path.dirname(__file__), "img"); os.makedirs(OUT, exist_ok=True)
FEE, SLIP = 0.0025, 0.0010                 # 25 bps fee + 10 bps slippage per side
STOP, TAKE = C.CRYPTO_STOP_PCT, C.CRYPTO_TP_PCT   # the bot's own 15% / 30%
OVERSOLD = 30                              # dip-buy trigger (RSI)
START = "2016-01-01"

REGIMES = [  # (label, start, end, last_n_bars)
    ("Full 2016→now", None, None, None),
    ("Bull 2020–21", "2020-03-15", "2021-11-10", None),
    ("Bear 2022", "2021-11-10", "2022-12-31", None),
    ("Recovery 2023–24", "2023-01-01", "2024-03-31", None),
    ("Recent down (1yr)", None, None, 365),
]


def fetch_daily(sym: str) -> pd.DataFrame:
    """TRUE daily bars via Yahoo period1/period2 (range='max' silently coarsens to weekly/monthly)."""
    yh = sym.replace("/", "-")
    p1 = int(time.mktime(time.strptime(START, "%Y-%m-%d"))); p2 = int(time.time())
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{yh}",
                     params={"period1": p1, "period2": p2, "interval": "1d"},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    res = r.json()["chart"]["result"][0]; q = res["indicators"]["quote"][0]
    return (pd.DataFrame({"date": pd.to_datetime(res["timestamp"], unit="s"),
                          "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"]})
            .dropna(subset=["close"]).sort_values("date").reset_index(drop=True))


def feats(df: pd.DataFrame) -> pd.DataFrame:
    df = add_features(df).reset_index(drop=True)
    gap = (df["EMA_fast"] - df["EMA_slow"]).abs() / df["EMA_slow"]
    df["conf"] = np.minimum(1.0, 0.5 + gap * 8)
    up = df["EMA_fast"] > df["EMA_slow"]
    df["mom_long"]    = up & (df["RSI"] < C.RSI_BULL_MAX) & (df["conf"] >= C.MIN_CONFIDENCE)
    df["dip_long"]    = df["RSI"] < OVERSOLD
    df["trend_short"] = (~up) & (df["RSI"] > C.RSI_BEAR_MIN) & (df["conf"] >= C.MIN_CONFIDENCE)
    return df


def run_trades(df, col, short, lo, hi):
    """List of (exit_date, net_return). Enter next open; exit on stop/take (stop priority)."""
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close")); dt = df["date"].values
    m = df[col].values; out = []; i = lo
    while i < hi - 1:
        if not m[i]: i += 1; continue
        if not short:
            entry = o[i+1]*(1+SLIP); sp, tp = entry*(1-STOP), entry*(1+TAKE); j = i+1; ex = None
            while j < hi:
                if l[j] <= sp: ex = sp*(1-SLIP); break
                if h[j] >= tp: ex = tp*(1-SLIP); break
                j += 1
            if ex is None: ex = c[hi-1]*(1-SLIP); j = hi
            out.append((dt[min(j, hi-1)], ex/entry - 1 - 2*FEE))
        else:
            entry = o[i+1]*(1-SLIP); sp, tp = entry*(1+STOP), entry*(1-TAKE); j = i+1; ex = None
            while j < hi:
                if h[j] >= sp: ex = sp*(1+SLIP); break
                if l[j] <= tp: ex = tp*(1+SLIP); break
                j += 1
            if ex is None: ex = c[hi-1]*(1+SLIP); j = hi
            out.append((dt[min(j, hi-1)], (entry-ex)/entry - 2*FEE))
        i = j + 1
    return out


def total_pct(trades):
    eq = 1.0
    for _, r in trades: eq *= (1 + r)
    return (eq - 1) * 100


def win_idx(df, start, end, last_n):
    if last_n is not None: return max(0, len(df) - last_n), len(df)
    d = df["date"].values
    lo = 0 if start is None else int(np.searchsorted(d, np.datetime64(start)))
    hi = len(df) if end is None else int(np.searchsorted(d, np.datetime64(end)))
    return lo, hi


def equity_curve(df, col, short):
    """Growth-of-$1 series over the whole df (flat while out of a trade)."""
    mult = np.ones(len(df)); pos = {pd.Timestamp(d): k for k, d in enumerate(df["date"])}
    for d, r in run_trades(df, col, short, 0, len(df)):
        k = pos.get(pd.Timestamp(d))
        if k is not None: mult[k] *= (1 + r)
    return np.cumprod(mult)


def main():
    coins = {s: feats(fetch_daily(s)) for s in C.CRYPTO_UNIVERSE}
    for s, df in coins.items():
        print(f"{s}: {len(df)} daily bars  {df['date'].iloc[0].date()} -> {df['date'].iloc[-1].date()}")

    STRATS = [("mom_long", False), ("dip_long", False), ("trend_short", True)]
    table = {}
    print(f"\n{'regime':22}{'mom_long':>11}{'dip_long':>11}{'short':>11}{'buy&hold':>11}")
    for label, s, e, ln in REGIMES:
        row = {}
        for col, short in STRATS:
            vals = []
            for df in coins.values():
                lo, hi = win_idx(df, s, e, ln)
                if hi - lo >= 70: vals.append(total_pct(run_trades(df, col, short, lo, hi)))
            row[col] = float(np.mean(vals)) if vals else float("nan")
        bhs = []
        for df in coins.values():
            lo, hi = win_idx(df, s, e, ln)
            if hi - lo >= 70: bhs.append((df["close"].values[hi-1]/df["close"].values[lo]-1)*100)
        row["bh"] = float(np.mean(bhs)) if bhs else float("nan")
        table[label] = row
        print(f"{label:22}{row['mom_long']:>11.0f}{row['dip_long']:>11.0f}{row['trend_short']:>11.0f}{row['bh']:>11.0f}")

    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt

    # Fig 1 — regime grouped bars (exclude Full for visual contrast)
    labels = [r[0] for r in REGIMES if r[0] != "Full 2016→now"]
    mom = [table[l]["mom_long"] for l in labels]; dip = [table[l]["dip_long"] for l in labels]
    sht = [table[l]["trend_short"] for l in labels]
    x = np.arange(len(labels)); w = 0.26
    fig, ax = plt.subplots(figsize=(10, 5.2))
    bars = [ax.bar(x-w, mom, w, label="momentum-long (chosen)", color="#2a7ab9"),
            ax.bar(x,   dip, w, label="dip-buying", color="#e4a33a"),
            ax.bar(x+w, sht, w, label="short (not executable)", color="#b0b7bf")]
    ax.axhline(0, color="#444", lw=0.8); ax.set_xticks(x); ax.set_xticklabels(labels, fontsize=9)
    ax.set_ylabel("Avg total return across BTC/ETH/SOL/LTC  (%)")
    ax.set_title("Strategy return by market regime — long-only momentum participates in\n"
                 "up-trends and abstains in down-trends (4-coin average, fees+slippage)", fontsize=11)
    ax.legend(fontsize=9, loc="upper right")
    for bs in bars:
        for b in bs:
            v = b.get_height()
            ax.annotate(f"{v:+.0f}", (b.get_x()+b.get_width()/2, v),
                        ha="center", va="bottom" if v >= 0 else "top", fontsize=7.5, color="#222")
    ax.grid(axis="y", alpha=0.25); fig.tight_layout()
    f1 = os.path.join(OUT, "crypto_regime_returns.png"); fig.savefig(f1, dpi=150); plt.close(fig); print("wrote", f1)

    # Fig 2 — BTC growth-of-$1 by strategy, log scale (BTC = longest history, representative)
    df = coins["BTC/USD"]
    fig, ax = plt.subplots(figsize=(10, 5.2))
    bh = (df["close"]/df["close"].iloc[0]).values
    ax.plot(df["date"], bh, "--", color="#9aa0a6", lw=1.1, label=f"buy & hold ({(bh[-1]-1)*100:+.0f}%)")
    for name, col, short, color in [("momentum-long", "mom_long", False, "#2a7ab9"),
                                    ("dip-buying", "dip_long", False, "#e4a33a"),
                                    ("short", "trend_short", True, "#c0392b")]:
        eq = equity_curve(df, col, short)
        ax.plot(df["date"], eq, color=color, lw=1.3, label=f"{name} ({(eq[-1]-1)*100:+.0f}%)")
    ax.set_yscale("log"); ax.set_ylabel("Growth of $1 (log scale)")
    ax.set_title("BTC/USD 2016→2026: growth of $1 by strategy (log scale).\n"
                 "Momentum-long compounds in bulls and sits out bears; buy&hold wins long-run but rides full drawdowns.",
                 fontsize=10.5)
    ax.legend(fontsize=9); ax.grid(alpha=0.25, which="both"); fig.tight_layout()
    f2 = os.path.join(OUT, "crypto_equity_curves.png"); fig.savefig(f2, dpi=150); plt.close(fig); print("wrote", f2)


if __name__ == "__main__":
    main()
