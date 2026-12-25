# Design: Regime Switcher (strategy selection by market regime)

**Status: ✅ BUILT (decision + log + notify layer) — 2026-12-23.** A decision layer that
reads the current market regime for each crypto symbol every run and picks the ONE strategy
that fits it. It **decides, explains, logs, and pings Discord on a regime change** — it does
not change *what trades* except that **momentum** (the one backtested, live rule) stays the
executor. The other strategies are announced + logged but **execution-gated** until each is
independently backtested. **OFF by default** (`REGIME_ENABLE`), so Account B is byte-identical
to before until you turn it on. Account A (options) is never touched.

## Guiding principle (same honesty bar as the rest of Risk Gate)
> **The bot decides which strategy fits, tells you why, and logs it — but it never deploys a
> strategy it hasn't honestly backtested into the live track record.** No discretionary
> override, no hindsight-tuned knobs, no "make it look active." Every decision is a pure,
> replayable function of the bars.

Why this matters: Account B is the live-running **paper mirror of the future real-money
Account C**. Anything that pollutes B's track record pollutes the one thing that makes C
trustworthy. So an unvalidated strategy may be *shown*, never *counted*.

## The regimes and the strategy each picks
Checked in **priority order — safety (downtrend) first**, so the bot can never rationalise
buying a dip inside a falling market (the exact mistake `research/backtest_regimes.py` already
measured as a loss).

| # | Regime | Detection (frozen thresholds) | Strategy | Action |
|---|---|---|---|---|
| 1 | **Downtrend** | ADX ≥ 25 **and** EMA_fast < EMA_slow | **Defensive** | Hold cash, no new entry |
| 2 | **Uptrend** | ADX ≥ 25 **and** EMA_fast > EMA_slow | **Momentum** | Buy strength (the live rule) |
| 3 | **Squeeze / coil** | ADX < 20 **and** band-width in bottom 15% | **Breakout** | Arm; buy only on a range-high break |
| 4 | **Oversold dip** | ADX < 20, RSI < 30, near range low | **Mean-reversion** | Buy the dip for the bounce |
| 5 | **Calm range** | ADX < 20, otherwise | **Grid** | Ladder buys low / sells high |
| 0 | **Transitional** | ADX between 20 and 25 (unclear) | **DCA-hold** | Defined do-nothing default |

Momentum ↔ mean-reversion are the two philosophies: buy strength in a trend, buy weakness in a
range. "Price is low" is only a buy when the regime says a bounce is likely — in a downtrend,
low keeps getting lower, so #1 abstains.

## Honesty properties (how it can't quietly cheat)
1. **Frozen, version-stamped thresholds** (`REGIME_THRESHOLDS_VERSION`, currently `v1-2026-12-23`)
   — stamped into every logged decision, so cutoffs can't be tuned in hindsight. Bump the
   version if you change any.
2. **Deterministic & pure** — same bars ⇒ same regime. No ML black box, no randomness, no
   discretion. Replayable from the log.
3. **Downtrend checked first** — structurally cannot knife-catch.
4. **Execution gating** (`REGIME_EXEC`) — only momentum places live orders by default. The
   others are logged as `announce-only (pending backtest)` and will not trade until both
   (a) their own backtest exists and (b) their env flag is set.
5. **Decoupled from the trade path** — the layer runs on free daily bars with no MCP session,
   wrapped in try/except, so a data quirk can never break trading.

## What it writes
- **`logs/regime-<account>.jsonl`** — one structured record per symbol per run: timestamp,
  regime, previous regime, chosen strategy, exec state, the full indicator readings, and the
  thresholds version. The honest, replayable trail.
- **`logs/regime_state.json`** — last regime seen per `account:symbol` (powers change detection).
- **Discord** — a quiet ping **only when a regime flips** (trades already ping separately), so
  the channel isn't spammed on every hourly run. No-op if `DISCORD_WEBHOOK_URL` is unset.
- **Journal summary** — a compact `| regime: BTC=uptrend/momentum, …` tag appended to the
  run's `ACTIVITY-B.md` line.

## How to turn it on
```bash
# local .env or the GitHub Actions env for trade-b.yml
REGIME_ENABLE=1
# momentum trades immediately (already backtested). To let a backtested strategy trade too:
REGIME_EXEC_MEANREV=1      # only after research/ has a mean-reversion backtest
REGIME_EXEC_BREAKOUT=1     # only after research/ has a breakout backtest
```
With `REGIME_ENABLE` unset, nothing classifies, nothing logs, no Discord — identical to before.

## Config knobs (`config.py`)
`REGIME_ADX_TREND` 25 · `REGIME_ADX_CHOP` 20 · `REGIME_RSI_OVERSOLD` 30 ·
`REGIME_RANGE_LOOKBACK` 20 · `REGIME_RANGE_LOW_FRAC` 0.35 · `REGIME_BB_PERIOD` 20 ·
`REGIME_BB_LOOKBACK` 120 · `REGIME_SQUEEZE_PCTILE` 0.15 · `REGIME_MIN_BARS` 130.

## Phase 2 (not built — deliberately)
- **Backtest each new strategy** (mean-reversion, breakout, grid) over the same regimes as
  `backtest_regimes.py`, warts-and-all, before flipping its exec flag.
- **Grid & DCA execution** need different order mechanics than a single long entry (a resting
  ladder / a periodic fixed-notional buy), so they stay decision-only in v1 — logged as
  `exec: not-implemented-v1`.
- Only after a strategy's honest backtest exists does its live execution get enabled.
