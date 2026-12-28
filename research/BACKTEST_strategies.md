# Backtest: every strategy on Account B

Written by `research/backtest_strategies.py` using prices to 2026-12-27. Coins: BTC, ETH, PAXG, LINK. The buy and sell rules are the
same code the live bot uses (`strategies.py`). Results are after estimated costs (0.25% fee and 0.10% slippage per side).

**No strategy here has a proven edge.** Results change with the period and the rules chosen.

## Each strategy by itself: average result per trade (number of trades)

| Strategy | to 2022 | 2023 on | fall 2018 | fall 2022 | last year |
|---|---|---|---|---|---|
| `MOMENTUM` | +3.6% (166) | +2.7% (69) | -3.6% (15) | -12.2% (24) | -4.3% (12) |
| `BREAKOUT` | +6.5% (29) | +6.1% (27) | -15.6% (2) | -14.1% (8) | -8.1% (6) |
| `DIP` | +0.3% (27) | +0.4% (31) | -3.8% (3) | -1.9% (7) | -5.3% (6) |
| `GRID` | -2.5% (35) | +1.1% (46) | -15.6% (1) | -1.8% (14) | -5.6% (8) |
| `UNCLEAR` | -0.2% (220) | +0.5% (131) | -6.0% (35) | -4.4% (51) | -3.7% (28) |
| `DOWNTREND` | +1.1% (91) | -1.6% (58) | -2.6% (27) | +0.3% (32) | -5.3% (21) |

## Buying in a downtrend: 40 versions

Four ways to spot a low price (20-day average below the 50-day) and ten ways to sell.

| Period | Versions with a positive average trade |
|---|---|
| to 2022 | 1 of 40 |
| 2023 on | 7 of 40 |
| fall 2018 | 1 of 40 |
| fall 2022 | 2 of 40 |
| last year | 0 of 40 |

The best version up to 2022 was **RSI back above 30, sell at +20% or -15%** (+1.1% per trade). From 2023 on it averaged
**-1.6%**. Buying on random downtrend days with the same sell rule averaged +1.0%, and the real
signal beat 2% of 400 random tries. `DOWNTREND` uses this version because the owner chose to try it on paper.

## The whole account at the live size

| Period | Today's rule only: result / worst drop / trades | All six on: result / worst drop / trades |
|---|---|---|
| 2018-05 to 2022 | +40% / -39% / 150 | +26% / -49% / 282 |
| 2023 on | +21% / -18% / 69 | +24% / -30% / 129 |
| last year | -8% / -12% / 12 | -12% / -22% / 26 |

## Limits

- `MOMENTUM` is tested on completed days. The live bot also looks at the current, unfinished day.
- Entries are at the next open; the live bot checks hourly. Fast crashes can fill worse than the stop.
- Orders this size could move the price more than assumed, especially in PAXG and LINK on Alpaca.
- PAXG and LINK were chosen in 2026, after their price history was known.
- The daily loss stop is not modelled.
