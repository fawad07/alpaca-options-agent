# v2 Build Plan — Multi-account + Crypto-spot (with broker stops)

**Status:** approved design; sequenced plan below. Build happens on a **`v2` branch**,
DRY_RUN-first, backward-compatible. `main` (V1) keeps running the live track record
untouched until we merge. Companion docs: `DESIGN_v2_multiaccount_multiasset.md`,
`ROADMAP_V2.md`.

## Locked decisions
- **Where:** `v2` branch off `main`; merge back when proven.
- **Accounts (stable vs experimental, NOT split by asset):**
  - **Account A** = current V1 (PA-REDACTED), kept **options-only** → preserves the paper's clean track record. Unchanged.
  - **Account B** = a **new paper account** = sandbox for the combined v2 agent (options + crypto) and all experiments.
  - Realized as **two independent deployments of one codebase** (A: options-only config; B: combined config) — **no in-process multi-account loop needed.** The account+asset *config* does the work. A stays pure because its config never includes crypto.
  - **Prerequisite for running B live:** user creates a 2nd Alpaca paper account + keys (not needed for backtester or refactor).
- **Assets:** stock/ETF **options** (as today) + crypto **spot** (BTC/USD, ETH/USD, SOL/USD, LTC/USD — config list, extensible; ETC dropped, not on Alpaca).
- **Crypto stop mechanism:** **B — broker/bracket stop orders** (Alpaca holds the stop; no blind window). Agent A-style checks remain only as a backup monitor.
- **Crypto percentages (a risk choice, not a proven setting):** **stop 15%**, **take-profit 30%**, **max-notional 15%/coin**. Starting config for paper account B. *Corrected 2026-12-28: this used to call them the middle of a robust range, but the backtest found no robust range (see `BACKTEST_crypto.md`).*
- **Risk budget:** one **global cap per account**. **Deployment B: cap 6** open total (options + crypto), 2%/trade, 5% daily halt → worst-case ~12% if all stops hit. Watchlist adds **GOOGL** (stocks: SPY,QQQ,AAPL,MSFT,NVDA,AMZN,TSLA,GOOGL; crypto: BTC,ETH,SOL,LTC).
  - ⚠️ **Per-deployment override (build in step 7 before merge):** Deployment **A stays cap 5, options-only, no GOOGL** (pure V1 track record). The cap/universe must become **per-account config** so merging v2 doesn't change A. Until that exists, do NOT merge v2 to main.
- **Edge/strategy path = Option B:** the WS1 backtest showed EMA/RSI beats buy-and-hold on **0/4 coins OOS** (no edge — same as options). So: **build the execution plumbing now** (multi-account, crypto orders, broker stops); treat **EMA/RSI as a placeholder** signal; **elevate the ensemble-ML workstream** to the priority for finding a *real*, OOS-validated edge. Honesty rule holds: no signal ships (crypto or ML) unless it survives out-of-sample.

## Key dependency to verify FIRST
Decision **B depends on Alpaca supporting stop/bracket orders for _crypto_** (confirmed for stocks; crypto order types are more limited). Also confirm **ETC/USD** is listed. → **Step 0** below. If crypto stops are NOT supported, we pause and choose: interim A (with a tighter/ more-frequent loop) or defer crypto until B is possible.

---

## The plan — 4 workstreams, sequenced

### Step 0 — Feasibility spikes (read-only, ~quick) 🔎
De-risk before any building.
- Verify **ETC/USD** is tradable + has data on Alpaca.
- Verify **crypto stop/bracket order support** via MCP `place_crypto_order` (order types accepted).
- Document findings. **If B unsupported → surface to you and decide.**
- **Deliverable:** a short feasibility note; go/no-go on B.

### Workstream 1 — Honest crypto backtester (offline; finds the numbers) 📊
Runs entirely offline on historical data; touches nothing live.
1. Pull historical bars for BTC/ETH/ETC (Alpaca `get_crypto_bars` and/or Yahoo).
2. Simulate the crypto-spot strategy: EMA/RSI entry → stop / take-profit / size exits, with fees + slippage modeled.
3. **Grid-sweep** stop% × TP% × size% across sensible ranges.
4. **Walk-forward, out-of-sample** validation (tune on older window, test on newer; roll forward).
5. Report a **robust plateau** (a range that works across periods), not a single spike.
- **Deliverable:** recommended robust ranges for stop%, TP%, size% — the inputs for the live crypto config.
- **Outcome (2026-12-28):** not achieved. No robust range was found; see `BACKTEST_crypto.md`.

### Workstream 2 — Core refactor on `v2` (additive, regression-tested) 🏗️
Each step is small, DRY_RUN-testable, and must leave single-account/options behavior identical.
1. **Account model** + `server_params(account)` / `mcp_session(account)`. One account = same behavior (regression check).
2. **Extract `OptionsHandler`** from `agent.run_live` — pure move, no behavior change.
3. **`InstrumentHandler` interface** + dispatch in `agent.py` (still options-only) — verify unchanged output.
4. **`data.fetch_bars(symbol, asset_class)`** crypto path + **`CryptoSpotHandler`** (DRY_RUN: prints intended crypto trades only).
5. **Crypto sizing in `risk.py`** (using backtested ranges) + **broker stop/bracket order** placement (decision B).
6. **Crypto live exits / position management** (broker stop is primary; agent monitors as backup).
7. **Second deployment (account B)** — a combined-config deployment pointed at account B's keys (options + crypto). No in-process loop; A's options-only deployment is just V1 unchanged. (Needs account B keys.)
8. **Journal + reporting**: add `account` + `asset_class` columns; update `dashboard.py`, `results.py`, `refresh_stats.py`.
9. **Cloud**: add a **24/7 `trade-crypto.yml`** workflow + per-account secrets; keep the market-hours options workflow.

### Workstream 3 — Validate & merge ✅
- Paper-run v2 (DRY_RUN then LIVE_PAPER on the 2 accounts) and confirm behavior.
- **Regression:** single-account/options output matches V1.
- Confirm broker stops actually fire on crypto in paper.
- **Merge `v2` → `main`**; cloud picks up the upgraded agent; track record continues.

---

## Sequencing (what depends on what)
```
Step 0 (feasibility)  ──►  gates Workstream 2 step 5 (broker stops) and crypto at all
Workstream 1 (backtest) ──►  feeds Workstream 2 step 5 (the crypto numbers)   [can run in parallel with WS2 steps 1–4]
Workstream 2 steps 1–4  ──►  refactor scaffolding (safe anytime)
Workstream 2 steps 5–9  ──►  need Step 0 (go) + WS1 (numbers)
Workstream 3            ──►  after all of WS2
```
So the **immediate next actions** are **Step 0** (verify B + ETC) and **Workstream 1** (backtester) — both are safe/offline and unblock everything else. The v2-branch refactor (WS2 steps 1–4) can proceed in parallel since it's behavior-preserving.

## Guardrails (every step)
- **DRY_RUN first**, always.
- **`main`/V1 stays live and untouched** until the final merge.
- Each step **small, testable, reversible**; keep single-account/options as the default so nothing regresses.
- **No real money** anywhere in v2 — paper only. (Real money is a separate, later, heavily-gated phase.)
- Honesty rule holds: backtest numbers must survive **out-of-sample**, or they don't ship.

## Definition of done (v2 milestone)
Two paper accounts, each trading stock-options + crypto-spot, with broker stops on crypto,
global per-account risk gates, one decision journal spanning accounts+assets, running
autonomously in the cloud (options market-hours, crypto 24/7) — merged to `main`, with the
single-account/options behavior provably unchanged.

## Still out of scope here (later phases)
Ensemble ML models, Discord "I'm doing X because Y" narration, the rebrand, and Phase 5
real money. This plan is strictly **multi-account + crypto-spot + broker stops + the backtester**.
