# Crypto backtest — honest results

Coins: BTC/USD, ETH/USD, LTC/USD, SOL/USD · daily 2021→2026 · fees 0.25%/side + slippage 0.10%/side.
Long-only spot; entry = live bull signal (EMA20>50, RSI<72); exit = −stop% / +take%.

## Buy-and-hold benchmark (the honest bar)
| Coin | Buy-hold total | Best strategy (full history) | Best (stop/take) |
|---|---|---|---|
| BTC/USD | +162% | -14% (maxDD -64%, 34 trades) | 10%/40% |
| ETH/USD | +246% | +1% (maxDD -74%, 33 trades) | 12%/40% |
| LTC/USD | -57% | +23% (maxDD -65%, 117 trades) | 12%/8% |
| SOL/USD | +5405% | +940% (maxDD -74%, 42 trades) | 18%/30% |

## Combos ranked by AVG total return across all 4 coins
(An average can be carried by one coin. Here it is: see the verdict.)

| stop / take | avg total across coins |
|---|---|
| 17.5% / 30% | +188% |
| 20.0% / 30% | +71% |
| 17.5% / 40% | +40% |
| 17.5% / 25% | +40% |
| 12.5% / 25% | +20% |
| 12.5% / 30% | +15% |
| 20.0% / 40% | +11% |
| 15.0% / 30% | +7% |
| 17.5% / 20% | -16% |
| 10.0% / 30% | -20% |

## Walk-forward — OUT-OF-SAMPLE (optimize on train, measure on unseen test)
| Coin | OOS windows | avg OOS return | avg buy-hold (same windows) | OOS beat B&H? |
|---|---|---|---|---|
| BTC/USD | 8 | -5.8% | +24.1% | no |
| ETH/USD | 8 | -5.1% | +13.4% | no |
| LTC/USD | 8 | -2.8% | +6.3% | no |
| SOL/USD | 6 | -16.2% | +119.9% | no |
| **ALL** | 30 | **-6.9%** | **+35.6%** | **no** |

## Ranges covered by the top 6 combos (NOT shown to be robust)
- **Stop %:** 12–20%
- **Take-profit %:** 25–40%
- **Position size:** from the 2%-risk rule ÷ stop%, capped at a max-notional (start 15%). Size scales risk, not edge, so it's a risk choice, not an optimization target.

## Honest verdict
- **No robust setting was found.** The positive averages above come from SOL alone. Without SOL, all 49 stop/take combinations lost money on average.
- **SOL's own result is unreliable:** its price file is missing 418 days (mostly July 2023 to August 2024).
- **It did not beat buy-and-hold** on unseen data for any of the four coins.
- **It did not reliably lower drawdown.** Measured daily at the live 15% / 30% setting, the worst drop was slightly deeper than holding for BTC (-79% vs -77%) and ETH (-87% vs -79%), and shallower for LTC (-73% vs -89%) and SOL (-73% vs -96%).
- The maxDD column above is measured only when trades close, so it understates the real drop.
- **Coins changed on 2026-12-28:** Account B now trades PAXG and LINK instead of SOL and LTC. The results above cover the OLD list; the new one is checked below.
- The 15% / 30% live setting is a risk choice, not a proven one. Paper trading on Account B tests that the bot runs correctly; it does not by itself prove an edge.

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
