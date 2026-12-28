"""
backtest_crypto.py — honest crypto-spot backtester (WS1, steps 1.2–1.5).

Long-only spot. Entry = the live BULL signal (EMA20>50 + RSI<72, conf>=MIN_CONFIDENCE).
Exit = -stop% or +take%, whichever hits first (bar high/low), stop given priority.
Fees + slippage modeled. Sweeps stop×take, then WALK-FORWARD out-of-sample validation,
compares to buy-and-hold, and writes research/BACKTEST_crypto.md.

Run:  .venv/bin/python research/backtest_crypto.py
"""
from __future__ import annotations
import os, sys, glob
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config as C
from signals import add_features

DATA = os.path.join(os.path.dirname(__file__), "data")
REPORT = os.path.join(os.path.dirname(__file__), "BACKTEST_crypto.md")
FEE = 0.0025          # 25 bps per side (Alpaca crypto taker ~ conservative)
SLIP = 0.0010         # 10 bps slippage per side
STOPS = [0.05, 0.075, 0.10, 0.125, 0.15, 0.175, 0.20]
TAKES = [0.08, 0.12, 0.16, 0.20, 0.25, 0.30, 0.40]


def load(path) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["date"])
    df = add_features(df)                      # EMA_fast/slow, RSI (causal)
    trend_up = df["EMA_fast"] > df["EMA_slow"]
    gap = (df["EMA_fast"] - df["EMA_slow"]).abs() / df["EMA_slow"]
    conf = np.minimum(1.0, 0.5 + gap * 8)
    df["bull"] = trend_up & (df["RSI"] < C.RSI_BULL_MAX) & (conf >= C.MIN_CONFIDENCE)
    return df.reset_index(drop=True)


def simulate(df: pd.DataFrame, stop: float, take: float, lo=None, hi=None) -> list[float]:
    """Return list of net per-trade returns over bars [lo,hi). Enter next open after a
    bull signal; exit on stop/take. Long-only, one position at a time."""
    o, h, l, c = df["open"].values, df["high"].values, df["low"].values, df["close"].values
    bull = df["bull"].values
    n = len(df)
    lo = 0 if lo is None else lo
    hi = n if hi is None else hi
    rets, i = [], lo
    while i < hi - 1:
        if not bull[i]:
            i += 1; continue
        entry = o[i + 1] * (1 + SLIP)          # fill next open, pay slippage
        sp, tp = entry * (1 - stop), entry * (1 + take)
        j = i + 1; exit_px = None
        while j < hi:
            if l[j] <= sp: exit_px = sp * (1 - SLIP); break      # stop first (conservative)
            if h[j] >= tp: exit_px = tp * (1 - SLIP); break
            j += 1
        if exit_px is None:
            exit_px = c[hi - 1] * (1 - SLIP)                     # close out at window end
            j = hi
        rets.append(exit_px / entry - 1 - 2 * FEE)              # fees both sides
        i = j + 1
    return rets


def metrics(rets: list[float]) -> dict:
    if not rets:
        return {"trades": 0, "win": 0, "avg": 0, "total": 0, "maxdd": 0, "pf": 0}
    r = np.array(rets)
    eq = np.cumprod(1 + r)
    peak = np.maximum.accumulate(eq)
    maxdd = ((eq - peak) / peak).min()
    wins, losses = r[r > 0], r[r <= 0]
    pf = (wins.sum() / -losses.sum()) if losses.sum() < 0 else float("inf")
    return {"trades": len(r), "win": (r > 0).mean() * 100, "avg": r.mean() * 100,
            "total": (eq[-1] - 1) * 100, "maxdd": maxdd * 100, "pf": pf}


def buy_hold(df, lo, hi):
    return (df["close"].values[hi - 1] / df["close"].values[lo] - 1) * 100


def walk_forward(df, train=548, test=183):
    """Rolling: optimize (stop,take) by profit factor on train, apply to next test window.
    Returns list of (test_total, bh_total, chosen)."""
    out, i, n = [], 0, len(df)
    while i + train + test <= n:
        tr_lo, tr_hi = i, i + train
        te_lo, te_hi = i + train, i + train + test
        best, best_pf = None, -1
        for st in STOPS:
            for tk in TAKES:
                m = metrics(simulate(df, st, tk, tr_lo, tr_hi))
                if m["trades"] >= 3 and m["pf"] > best_pf and np.isfinite(m["pf"]):
                    best_pf, best = m["pf"], (st, tk)
        if best:
            te = metrics(simulate(df, best[0], best[1], te_lo, te_hi))
            out.append((te["total"], buy_hold(df, te_lo, te_hi), best))
        i += test
    return out


# Fixed text, not recalculated: the 2026-12-28 check of the new coin list.
NEW_COINS = """\
## New coin list check — BTC, ETH, PAXG (gold), LINK
One-off check run 2026-12-28 on daily prices from 2022-03-08 to 2026-12-27, at the live 15% / 30% setting, same fees and slippage. These figures are a fixed snapshot: this script does not recalculate them.

| Coin | Strategy | Buy-hold | Trades | Worst drop (strategy / hold) | Beats same signals on random dates |
|---|---|---|---|---|---|
| BTC/USD | -71% | +27% | 20 | -72% / -67% | 39% of the time |
| ETH/USD | -52% | -39% | 22 | -66% / -73% | 63% |
| PAXG/USD | +118% | +75% | 8 | -35% / -36% | 80% |
| LINK/USD | -47% | -41% | 34 | -67% / -76% | 20% |

- **Still no edge.** Real timing skill would usually score about 95% or more in the last column (1,000 date-shifted copies of each coin's signals). Scores move by about 3 points from one random draw to the next; using every possible shift gives BTC 37%, ETH 61%, PAXG 83%, LINK 20%.
- **Gold carries the result.** Without PAXG, all 49 stop/take combinations lost money on average; with it, 2 of 49 were positive, and only slightly. PAXG made just 8 trades and was held 82% of the time while gold rose.
- **LINK lost money with all 49 combinations.**
- **Unseen windows (30, about 6 months each; BTC, ETH and LINK from March 2021):** the live setting averaged +1%, against +23% for holding. The exact start date matters: across 76 start dates from January to May 2021, the strategy averaged between -2% and +5% and holding between +12% and +26%. The strategy was behind every time.
- **Whole account at the live position size (about 13% per coin):** strategy -11% with a worst drop of -27%; holding the same amounts +3% with a worst drop of -39%. The strategy's drop was smaller here, but it was in cash more of the time and still finished behind. This lets the bot buy again the day after a sale; waiting one more day, as the per-coin table does, gives -6% with a worst drop of -25%.

Limits:
- PAXG prices are from Yahoo because Alpaca's history is missing 971 days. On shared days they differ by 0.07% at the median and 6% at most. The other coins use Alpaca prices.
- PAXG was chosen after gold had already risen, so its past result is flattering.
- Signals from unfinished days and stop-limit orders that fail to fill are not modelled.
"""


def main():
    files = sorted(glob.glob(os.path.join(DATA, "*.csv")))
    coins = {os.path.basename(f).replace("-", "/").replace(".csv", ""): load(f) for f in files}

    # ---- full-history sweep (robustness plateau) ----
    plateau = {}   # (stop,take) -> list of per-coin total returns
    per_coin_best = {}
    for name, df in coins.items():
        best = None
        for st in STOPS:
            for tk in TAKES:
                m = metrics(simulate(df, st, tk))
                plateau.setdefault((st, tk), []).append(m["total"])
                if best is None or m["total"] > best[1]["total"]:
                    best = ((st, tk), m)
        per_coin_best[name] = best

    plateau_avg = {k: float(np.mean(v)) for k, v in plateau.items()}
    ranked = sorted(plateau_avg.items(), key=lambda kv: kv[1], reverse=True)

    # ---- walk-forward OOS ----
    wf = {name: walk_forward(df) for name, df in coins.items()}

    # ---- write report ----
    L = ["# Crypto backtest — honest results", "",
         f"Coins: {', '.join(coins)} · daily 2021→2026 · fees {FEE*100:.2f}%/side + slippage {SLIP*100:.2f}%/side.",
         "Long-only spot; entry = live bull signal (EMA20>50, RSI<72); exit = −stop% / +take%.", ""]

    L += ["## Buy-and-hold benchmark (the honest bar)"]
    L += ["| Coin | Buy-hold total | Best strategy (full history) | Best (stop/take) |",
          "|---|---|---|---|"]
    for name, df in coins.items():
        bh = buy_hold(df, 0, len(df))
        (st, tk), m = per_coin_best[name]
        L.append(f"| {name} | {bh:+.0f}% | {m['total']:+.0f}% (maxDD {m['maxdd']:.0f}%, {m['trades']} trades) | {st*100:.0f}%/{tk*100:.0f}% |")
    L += [""]

    L += ["## Combos ranked by AVG total return across all 4 coins",
          "(An average can be carried by one coin. Here it is: see the verdict.)", "",
          "| stop / take | avg total across coins |", "|---|---|"]
    for (st, tk), v in ranked[:10]:
        L.append(f"| {st*100:.1f}% / {tk*100:.0f}% | {v:+.0f}% |")
    L += [""]

    L += ["## Walk-forward — OUT-OF-SAMPLE (optimize on train, measure on unseen test)"]
    L += ["| Coin | OOS windows | avg OOS return | avg buy-hold (same windows) | OOS beat B&H? |",
          "|---|---|---|---|---|"]
    oos_all, bh_all = [], []
    for name, rows in wf.items():
        if not rows:
            L.append(f"| {name} | 0 | – | – | – |"); continue
        te = np.mean([r[0] for r in rows]); bh = np.mean([r[1] for r in rows])
        oos_all += [r[0] for r in rows]; bh_all += [r[1] for r in rows]
        L.append(f"| {name} | {len(rows)} | {te:+.1f}% | {bh:+.1f}% | {'yes' if te>bh else 'no'} |")
    if oos_all:
        L.append(f"| **ALL** | {len(oos_all)} | **{np.mean(oos_all):+.1f}%** | **{np.mean(bh_all):+.1f}%** | **{'yes' if np.mean(oos_all)>np.mean(bh_all) else 'no'}** |")
    L += [""]

    # parameter box covering the top cells (descriptive only)
    top = [k for k, _ in ranked[:6]]
    sset = sorted({k[0] for k in top}); tset = sorted({k[1] for k in top})
    L += ["## Ranges covered by the top 6 combos (NOT shown to be robust)",
          f"- **Stop %:** {min(sset)*100:.0f}–{max(sset)*100:.0f}%",
          f"- **Take-profit %:** {min(tset)*100:.0f}–{max(tset)*100:.0f}%",
          f"- **Position size:** from the 2%-risk rule ÷ stop%, capped at a max-notional (start 15%). "
          "Size scales risk, not edge, so it's a risk choice, not an optimization target.",
          "",
          # Written by hand for the 2021-01 → 2026-09 data. Re-check every number if the data changes.
          '## Honest verdict',
          '- **No robust setting was found.** The positive averages above come from SOL alone. Without SOL, all 49 stop/take combinations lost money on average.',
          "- **SOL's own result is unreliable:** its price file is missing 418 days (mostly July 2023 to August 2024).",
          '- **It did not beat buy-and-hold** on unseen data for any of the four coins.',
          '- **It did not reliably lower drawdown.** Measured daily at the live 15% / 30% setting, the worst drop was slightly deeper than holding for BTC (-79% vs -77%) and ETH (-87% vs -79%), and shallower for LTC (-73% vs -89%) and SOL (-73% vs -96%).',
          '- The maxDD column above is measured only when trades close, so it understates the real drop.',
          '- **Coins changed on 2026-12-28:** Account B now trades PAXG and LINK instead of SOL and LTC. The results above cover the OLD list; the new one is checked below.',
          '- The 15% / 30% live setting is a risk choice, not a proven one. Paper trading on Account B tests that the bot runs correctly; it does not by itself prove an edge.',
          ""]

    open(REPORT, "w").write("\n".join(L) + "\n" + NEW_COINS)
    print("\n".join(L[:4]))
    print(f"...\nWrote {os.path.relpath(REPORT)}")
    if oos_all:
        print(f"OOS (all): strategy {np.mean(oos_all):+.1f}% vs buy-hold {np.mean(bh_all):+.1f}% per window")


if __name__ == "__main__":
    main()
