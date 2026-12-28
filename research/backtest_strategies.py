"""
backtest_strategies.py — tests every strategy B runs, using the SAME rules as the live bot (strategies.py).

  1. each strategy by itself
  2. 40 ways to buy in a downtrend: picked on data to 2022, judged on 2023 onward
  3. the whole account, with today's rule only and with everything on

Buys at the next day's open. Costs: 0.25% fee + 0.10% slippage per side. If a day touches both the stop
and the target, the stop is assumed to come first. Prices: Yahoo daily, downloaded on every run.

Writes research/BACKTEST_strategies.md.   Run: .venv/bin/python research/backtest_strategies.py
"""
from __future__ import annotations
import os, sys, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np, pandas as pd, requests
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config as C, strategies as ST

FEE, SLIP, SIZE = .0025, .001, C.MAX_RISK_PER_TRADE_PCT / C.CRYPTO_STOP_PCT
COINS = [p.split('/')[0] for p in C.CRYPTO_UNIVERSE]
REPORT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'BACKTEST_strategies.md')
PERIODS = {'to 2022': (None, '2023-01-01'), '2023 on': ('2023-01-01', None), 'fall 2018': ('2018-01-01', '2019-01-01'),
           'fall 2022': ('2021-11-10', '2023-01-01'), 'last year': (None, None)}


def fetch(coin):
    r = requests.get(f'https://query1.finance.yahoo.com/v8/finance/chart/{coin}-USD', timeout=30, headers={'User-Agent': 'Mozilla/5.0'},
                     params={'period1': 1451606400, 'period2': int(time.time()), 'interval': '1d'}).json()['chart']['result'][0]
    q = r['indicators']['quote'][0]
    d = pd.DataFrame({k: q[k] for k in ('open', 'high', 'low', 'close')}, index=pd.to_datetime(r['timestamp'], unit='s')).dropna()
    d = ST.completed(d)
    if d.empty:
        raise SystemExit(f'{coin}: no price for yesterday yet, try again later')
    f = ST.features(d)
    down, rsi = (f['EMA_fast'] < f['EMA_slow']) & (f['regime'] != 'unknown'), f['RSI']
    lo, hi = f['low'].rolling(20).min(), f['high'].rolling(20).max()
    f['down'], f['at_ema20'] = down, f['close'] >= f['EMA_fast']
    f['RSI below 30'], f['RSI back above 30'] = down & (rsi < 30), f['DOWNTREND']
    f['10% under average'], f['20-day low'] = down & (f['close'] <= f['EMA_fast'] * .9), down & ((f['close'] - lo) / (hi - lo + 1e-9) <= .1)
    return f


def trades(f, buy, take=None, exit_on=None, stop=C.CRYPTO_STOP_PCT):
    o, h, l, c = (f[k].values for k in ('open', 'high', 'low', 'close'))
    sell = f[exit_on].values if exit_on else None
    out, nxt, n = [], 0, len(f)
    for i in np.flatnonzero(buy):
        if i < nxt or i + 1 >= n:
            continue
        e, j, px = o[i + 1] * (1 + SLIP), i + 1, None
        while j < n:
            if l[j] <= e * (1 - stop): px = e * (1 - stop); break
            if take and h[j] >= e * (1 + take): px = e * (1 + take); break
            if sell is not None and sell[j] and j + 1 < n: j += 1; px = o[j]; break
            j += 1
        if px is None: j, px = n - 1, c[-1]
        out.append(px * (1 - SLIP) / e - 1 - 2 * FEE); nxt = j + 1
    return out


def cut(f, period):
    a, b = PERIODS[period]
    if period == 'last year': a = f.index[-1] - pd.Timedelta(days=364)
    f = f[f['regime'] != 'unknown']
    return f[(f.index >= pd.Timestamp(a or '2000-01-01')) & (f.index < pd.Timestamp(b or '2100-01-01'))]


def average(F, buy, period, **kw):
    parts = [cut(f, period) for f in F.values()]
    t = [x for f in parts if len(f) >= 60 for x in trades(f, f[buy].values.astype(bool), **kw)]
    return len(t), np.mean(t) * 100 if t else 0.0


def account(F, use, start, end=None):
    rows = {k: f.to_dict('index') for k, f in F.items()}
    days = [d for d in sorted(set().union(*[f.index for f in F.values()])) if d >= pd.Timestamp(start) and (end is None or d < pd.Timestamp(end))]
    cash, pos, want, leave, eq, n = 100., {}, {}, set(), [], 0

    def close(k, px):
        nonlocal cash, n
        q, _, _ = pos.pop(k); cash += q * px * (1 - SLIP) * (1 - FEE); n += 1
    for d in days:
        for k in [k for k in leave if k in pos and d in rows[k]]: close(k, rows[k][d]['open'])
        leave, E = set(), eq[-1] if eq else 100.
        for k, u in want.items():
            if d in rows[k] and k not in pos:
                e = rows[k][d]['open'] * (1 + SLIP); usd = E * SIZE; pos[k] = (usd / e, e, u); cash -= usd * (1 + FEE)
        want = {}
        for k in list(pos):
            if d not in rows[k]: continue
            r, (_, e, u) = rows[k][d], pos[k]; rule = ST.RULES[u]
            if r['low'] <= e * (1 - C.CRYPTO_STOP_PCT): close(k, e * (1 - C.CRYPTO_STOP_PCT))
            elif rule.take and r['high'] >= e * (1 + rule.take): close(k, e * (1 + rule.take))
            elif rule.exit_on and r[rule.exit_on]: leave.add(k)
        eq.append(cash + sum(q * rows[k].get(d, {}).get('close', e) for k, (q, e, _) in pos.items()))
        for k in F:
            if k not in pos and d in rows[k]:
                u = next((u for u in use if rows[k][d][u]), None)
                if u: want[k] = u
    q = np.array(eq)
    return q[-1] - 100, (q / np.maximum.accumulate(q) - 1).min() * 100, n


def main():
    with ThreadPoolExecutor(4) as ex:
        F = dict(zip(COINS, ex.map(fetch, COINS)))
    last = F[COINS[0]].index[-1].date()
    L = ['# Backtest: every strategy on Account B', '',
         f'Written by `research/backtest_strategies.py` using prices to {last}. Coins: {", ".join(COINS)}. The buy and sell rules are the',
         'same code the live bot uses (`strategies.py`). Results are after estimated costs (0.25% fee and 0.10% slippage per side).', '',
         '**No strategy here has a proven edge.** Results change with the period and the rules chosen.', '',
         '## Each strategy by itself: average result per trade (number of trades)', '',
         '| Strategy | ' + ' | '.join(PERIODS) + ' |', '|---|' + '---|' * len(PERIODS)]
    for u in ST.LABELS:
        r = ST.RULES[u]; cells = [average(F, u, p, take=r.take, exit_on=r.exit_on) for p in PERIODS]
        L.append(f'| `{u}` | ' + ' | '.join(f'{a:+.1f}% ({n})' for n, a in cells) + ' |')

    ways = [(b, kw) for b in ('RSI below 30', 'RSI back above 30', '10% under average', '20-day low') for kw in
            [dict(take=t, stop=s) for t in (.05, .08, .12, .20) for s in (.08, .15)] + [dict(exit_on='at_ema20', stop=s) for s in (.08, .15)]]
    res = [(b, kw, {p: average(F, b, p, **kw)[1] for p in PERIODS}) for b, kw in ways]
    best = max(res, key=lambda r: r[2]['to 2022'])
    say = lambda kw: (f"sell at +{kw['take']:.0%}" if kw.get('take') else 'sell at the 20-day average') + f" or -{kw['stop']:.0%}"
    f23 = {k: cut(f, '2023 on') for k, f in F.items()}; rng, draws = np.random.default_rng(0), []
    for _ in range(400):
        t = []
        for f in f23.values():
            m, d = np.zeros(len(f), bool), np.flatnonzero(f['down'].values)
            m[rng.choice(d, min(int(f[best[0]].sum()), len(d)), False)] = True; t += trades(f, m, **best[1])
        draws.append(np.mean(t) * 100)
    L += ['', '## Buying in a downtrend: 40 versions', '', 'Four ways to spot a low price (20-day average below the 50-day) and ten ways to sell.', '',
          '| Period | Versions with a positive average trade |', '|---|---|'] + [f'| {p} | {sum(r[2][p] > 0 for r in res)} of {len(res)} |' for p in PERIODS]
    L += ['', f"The best version up to 2022 was **{best[0]}, {say(best[1])}** ({best[2]['to 2022']:+.1f}% per trade). From 2023 on it averaged",
          f"**{best[2]['2023 on']:+.1f}%**. Buying on random downtrend days with the same sell rule averaged {np.mean(draws):+.1f}%, and the real",
          f"signal beat {np.mean(best[2]['2023 on'] > np.array(draws)):.0%} of 400 random tries. `DOWNTREND` uses this version because the owner chose to try it on paper."]
    L += ['', '## The whole account at the live size', '', '| Period | Today\'s rule only: result / worst drop / trades | All six on: result / worst drop / trades |', '|---|---|---|']
    for name, a, b in (('2018-05 to 2022', '2018-05-01', '2023-01-01'), ('2023 on', '2023-01-01', None), ('last year', str(last - pd.Timedelta(days=364)), None)):
        L.append(f'| {name} | ' + ' | '.join('{:+.0f}% / {:.0f}% / {}'.format(*account(F, use, a, b)) for use in (('MOMENTUM',), ST.LABELS)) + ' |')
    L += ['', '## Limits', '', '- `MOMENTUM` is tested on completed days. The live bot also looks at the current, unfinished day.',
          '- Entries are at the next open; the live bot checks hourly. Fast crashes can fill worse than the stop.',
          '- Orders this size could move the price more than assumed, especially in PAXG and LINK on Alpaca.',
          '- PAXG and LINK were chosen in 2026, after their price history was known.', '- The daily loss stop is not modelled.', '']
    with open(REPORT, 'w') as f: f.write('\n'.join(L))
    print('\n'.join(L))


if __name__ == '__main__':
    main()
