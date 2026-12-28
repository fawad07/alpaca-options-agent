# Design: market types (regimes)

**Changed 2026-12-28.** This used to be a switcher that picked a strategy but let only momentum trade. Now
`regime.py` only names the type of market. The buy and sell rules, and which strategies are on, moved to
`strategies.py` and `accounts.py`. See
[the design](superpowers/specs/2026-12-28-b-all-strategies-design.md).

The original version had two safety rules that Account B no longer follows, by the owner's decision, because
it is paper money: never buy in a downtrend, and never let a strategy trade before its backtest looks good.
An account that lists only `MOMENTUM` still follows both.

## Market types, checked in this order
| Type | How it is detected |
|---|---|
| `downtrend` | ADX 25 or more, 20-day average below the 50-day |
| `uptrend` | ADX 25 or more, 20-day average above the 50-day |
| `squeeze` | ADX under 20, price bands in the tightest 15% |
| `oversold_dip` | ADX under 20, RSI under 30, bottom 35% of the 20-day range |
| `calm_range` | ADX under 20, otherwise |
| `transitional` | ADX from 20 up to 25 |

- **Repeatable:** the same prices always give the same answer.
- **Fixed cutoffs:** they are in `config.py`, and the version (`REGIME_THRESHOLDS_VERSION`) is written into
  every log line. Change the version if you change a cutoff.
- **Completed days only,** so a type can change at most once a day.

## What it writes
- `regime-state-<account>.json`: the last type seen per coin. The cloud run commits it, so Discord hears about
  a change once instead of every hour.
- `logs/regime-<account>.jsonl`: one line per coin per run, on the computer that ran it.

`REGIME_ENABLE=1` adds these notes to an account that runs only `MOMENTUM`.
