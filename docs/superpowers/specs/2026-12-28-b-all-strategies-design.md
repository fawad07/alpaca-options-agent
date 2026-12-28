# Design: all strategies on for paper Account B, with a label on every coin

**Status: approved by the owner and built, 2026-12-28.** Size: a project (new buy and sell rules).

## Why
Account B is paper money, so it is the place to find out which strategies work. Today only one of them
can trade. The owner wants all of them on, including buying in a downtrend and selling when the price
rises, and wants each coin to show which strategy bought it.

## Goals
- Six strategies can buy on B. Each position carries the label of the strategy that bought it.
- That strategy's own sell rule applies until the coin is sold.
- Profit and loss can be added up per strategy.

## Not goals
- No change to Account A. Nothing here is switched on for the future real-money Account C.
- No claim that any strategy has an edge.

## Strategies, in priority order
If two want the same coin, the first in this list gets it. One label per coin at a time.

| Label | Buys when | Sells at |
|---|---|---|
| `MOMENTUM` | today's rule, unchanged | +30% / -15% |
| `BREAKOUT` | prices were squeezed in the last 10 days, then close above the 20-day high | +30% / -15% |
| `DIP` | ADX < 20, RSI < 30, bottom 35% of the 20-day range | close at or above the 20-day average / -15% |
| `GRID` | calm sideways market, bottom 25% of the 20-day range | close in the top 25% of the range / -15% |
| `UNCLEAR` | ADX from 20 up to 25 | +10% / -15% |
| `DOWNTREND` | 20-day average below 50-day, RSI climbs back above 30 | +20% / -15% |
| `CASH` | never buys; shown when no rule applies | - |

`GRID` is one buy and one sell, not a ladder of orders.

## Rules
- **Size:** the same for every strategy, using the existing rule (2% of the account at risk / 15% stop),
  about $13,300. Owner's decision. A quarter size for new strategies was suggested and declined.
- **Stops:** every position gets a stop-limit sell order at Alpaca at -15%, as today.
- **Daily prices:** the five new strategies use completed days only, which is how they were tested.
  `MOMENTUM` keeps using the current day too, as today.
- **One buy per coin, per strategy, per day,** so a coin that is stopped out is not bought straight back
  by the same strategy.
- **Existing limits stay:** 6 slots, the daily loss stop, long-only, paper-only. Building this showed that the
  daily loss stop had never worked (it compared today's equity with itself). It is fixed for B and unchanged
  for A, which has the same problem.

## Where the label lives
In Alpaca's `client_order_id` on the buy order, for example `rg-DIP-LINKUSD-20261227`. The cloud runs keep
no memory between them, so the broker is the safest place. Alpaca rejects a repeated ID, which also
enforces the one-buy-per-day rule. `MOMENTUM` adds a time to its ID so its behavior does not change. A
position with no readable label is treated as `MOMENTUM` and reported.

## What the owner sees
- A stop that fills at Alpaca between runs is not in the journal, as before; the results command counts it.
- Journal and Discord: `BOUGHT 2.1300 ETH/USD [UNCLEAR]` and `SOLD ETH/USD [UNCLEAR] +10%`.
- Each run lists every coin with its label, or `CASH`.
- `./run.sh strategies b`: trades, win rate, and profit or loss per strategy, from Alpaca's records.
- A Discord message when a coin's market type changes. The last type is saved with the journal, because
  otherwise every hourly run would report a change.

## Approaches considered
1. **All on, new strategies at 1/4 size.** Smallest worst drop in the test. Suggested, not chosen.
2. **All on at full size.** Chosen by the owner: the size B has used for its coin trades so far.
3. **Only `BREAKOUT` and `DIP` on, `DOWNTREND` logged.** Not chosen: the owner wants everything on.

## What the tests showed (research, 2026-12-28)
Whole account at full size, after estimated fees and slippage:

| | 2018-2022 | 2023-now | Worst drop since 2023 | Last year |
|---|---|---|---|---|
| Today's rule only | +40% | +21% | -18% | -8% |
| All six on | +26% | +24% | -30% | -12% |

`DOWNTREND` was the weakest: 40 versions were tried and none made money on average in the last year. The
version used here was the best up to 2022, then lost 1.6% per trade from 2023. The differences are too small
to prove anything in either direction.

## Build and safety
- One list per account in `accounts.py` says which strategies may buy. A and any new account default to
  today's rule only. Removing a name from B's list stops new buys; coins it already holds keep their sell rule.
- The live rules and the backtest share the same code, and the backtest is saved in `research/`.
- Tests use a fake broker: each buy and sell rule, label read-back, priority, no repeat buy, a missing
  label, and A unchanged.
- Delivered as its own PR. The owner merges it.
