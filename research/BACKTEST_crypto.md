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
- **Coins changed on 2026-12-28:** Account B now trades PAXG and LINK instead of SOL and LTC. These results cover the OLD list.
- The 15% / 30% live setting is a risk choice, not a proven one. Paper trading on Account B tests that the bot runs correctly; it does not by itself prove an edge.

