# 🛡️ Risk Gate — Honest Autonomous Trading Agent

An autonomous agent that trades a **paper** Alpaca account **through the Alpaca MCP server**.
Its edge isn't a magic signal — it's **discipline, risk gates, and honesty**. Every decision is
logged; the strategy is openly reported to have no proven edge out-of-sample. **Paper money only.**

- **Account A** — the original **options-only** agent (the hackathon entry). Kept pure.
- **Account B** — **crypto-only since 2026-11-27 (13:25 CST)**; it was an **options + crypto** agent
  before that. Repurposed as the 24/7 live-running **paper mirror of the future live crypto
  Account C**. (The switch deliberately ended the original A-vs-B options comparison.)

> Not financial advice. Educational project. Paper trading only — never real money.

---

## 📁 Directory map

```
alpaca-options-agent/
│
├── CORE AGENT (flat modules — imported by name; keep at root)
│   ├── config.py          central settings + risk params (reads keys from .env)
│   ├── accounts.py        per-account profiles (A = options-only; B = crypto-only since 2026-11-27)
│   ├── agent.py           the brain: rank signals → risk gates → place trades → journal
│   ├── signals.py         the "AI logic" (EMA/RSI → bull/bear/neutral)
│   ├── regime.py          opt-in regime switcher: reads market regime → picks a strategy (decide+log+Discord)
│   ├── data.py            daily price bars (stocks + crypto) via Yahoo
│   ├── risk.py            the risk gates (sizing, caps, daily-loss halt)
│   ├── journal.py         per-account decision journal (activity*.csv / ACTIVITY*.md)
│   ├── mcp_client.py      talks to Alpaca THROUGH the MCP server (orders, positions)
│   └── mcp_test.py        launches the MCP server; verifies the connection
│
├── instruments/          how each asset class is traded (the swappable handlers)
│   ├── base.py            the InstrumentHandler interface
│   ├── options.py         OptionsHandler (ATM contract, premium, defined risk)
│   └── crypto.py          CryptoSpotHandler (long-only, broker stop_limit, agent TP)
│
├── ENTRYPOINTS & SCRIPTS (run these)
│   ├── cron_once.py       one market-gated pass — used by the cloud workflows
│   ├── run.sh             THE launcher — menu, or ./run.sh <status|compare|dashboard|trade|autopilot|results|market>
│   └── market_open.py     prints OPEN/CLOSED
│
├── APPS
│   ├── dashboard.py       live status web dashboard (→ localhost:8095)
│   ├── results.py         one-command P&L numbers
│   └── templates/         dashboard HTML
│
├── ACCOUNT JOURNALS (auto-written each run)
│   ├── activity.csv / ACTIVITY.md        account A decision journal
│   └── activity-B.csv / ACTIVITY-B.md    account B decision journal
│
├── tools/                standalone dev/verification scripts
│   ├── test_connection.py   check account connects
│   └── test_select.py       pick + price an ATM option per symbol via MCP
│
├── research/             offline analysis (never touches live trading)
│   ├── backtest_crypto.py / backtest_fetch.py   crypto backtester (walk-forward OOS)
│   ├── backtest_signal.py                       v1 options OOS honesty check
│   ├── refresh_stats.py                         account-aware track-record snapshot
│   ├── stats_history*.csv / stats_snapshot*.md  the growing track record (A and B)
│   ├── build_paper_pdf.py + RESEARCH_PAPER.*    the research paper
│   ├── ml/                                      ML phase (M0–M1, levers L1/L2/L3) — see ml/README.md
│   ├── data/                                    cached historical crypto bars
│   └── *.md                                     v2 design, plan, backtest, Step 0, ML docs
│
├── submission/           hackathon deliverables (deck, write-up, video script, cover, social)
├── docs/                 guides (automation, deploy, monitoring, plan, tracker, checklist)
│   └── DESIGN_*.md       design docs: regime switcher (built), harvest/withdrawal (C plan), cashout, …
├── .github/workflows/    cloud autonomy (see below)
│
└── config: .env.example · requirements.txt · render.yaml · LICENSE · build_deck.js · .gitignore
```

---

## 👥 The two accounts (deployments)

Same codebase, selected by the `DEPLOY_ACCOUNT` env var (default `A`):

| | **Account A** | **Account B** |
|---|---|---|
| Trades | options only | **crypto spot only** (was options + crypto until 2026-11-27) |
| Position cap | 5 | 6 |
| Fill order | universe (V1) | calibrated confidence (L1) |
| Schedule | market hours | **24/7** (crypto trades around the clock) |
| Keys (`.env`) | `ALPACA_API_KEY` | `ALPACA_B_API_KEY` |
| Journal | `activity.csv` | `activity-B.csv` |

---

## ⚙️ Setup (once)
```bash
cd ~/Desktop/alpaca-options-agent
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then paste your PAPER keys into .env
```

## ▶️ Run
```bash
# Dry run (no orders — prints intended trades). Try either account:
AGENT_MODE=DRY_RUN .venv/bin/python agent.py                 # account A (options)
AGENT_MODE=DRY_RUN DEPLOY_ACCOUNT=B .venv/bin/python agent.py # account B (crypto-only)

# Live status dashboard
.venv/bin/python dashboard.py            # → http://localhost:8095

# Daily monitoring
./run.sh                                 # menu of everything
./run.sh status                          # cloud runs + journals + A/B P&L
./run.sh trade                           # force a cloud pass (A + B)

# Verify plumbing
.venv/bin/python tools/test_connection.py
.venv/bin/python research/backtest_signal.py   # options OOS honesty check
```

## ☁️ Cloud autonomy (`.github/workflows/`)
| Workflow | What | Cadence |
|---|---|---|
| `trade.yml` | account A agent | market hours |
| `trade-b.yml` | account B crypto-only agent | 24/7 |
| `snapshot.yml` | account A daily track-record snapshot | daily |
| `snapshot-b.yml` | account B daily track-record snapshot | daily |

## 🚦 Risk gates (the heart of it)
Per account: **≤2%** risked/trade · **≤ cap** open positions · **5%** daily-loss halt ·
defined-risk (long only) · options 14–60 DTE, TP+50%/SL−50% · crypto stop 15% / TP 30% /
≤15% notional per coin, with a broker `stop_limit` on every position.

## 🔀 Strategy regime switcher (opt-in, OFF by default)
A decision layer (`regime.py`) that, each run, reads the market regime for every crypto symbol
and picks the ONE strategy that fits it — then **decides, explains, logs, and pings Discord on a
regime change.** It does **not** change *what trades*: **momentum** (the one backtested, live
rule) stays the only executor; the other strategies are *announced and logged but execution-gated*
until each is independently backtested. So an unvalidated idea can be **shown, never counted** —
which keeps Account B's track record (the mirror of the future real-money C) trustworthy.

| Regime (checked safety-first) | Strategy | Action |
|---|---|---|
| Downtrend (ADX≥25, fast<slow) | Defensive | hold cash — **checked first, never knife-catches** |
| Uptrend (ADX≥25, fast>slow) | Momentum | buy strength *(the live rule)* |
| Squeeze (ADX<20, tight bands) | Breakout | arm; buy only on a range-high break |
| Oversold dip (ADX<20, RSI<30, near low) | Mean-reversion | buy the dip for a bounce |
| Calm range (ADX<20) | Grid | ladder buys/sells |
| Transitional (ADX 20–25) | DCA-hold | defined do-nothing |

Honest by construction: **frozen, version-stamped thresholds** (can't be tuned in hindsight),
**deterministic & pure** (same bars ⇒ same regime, replayable from the log), and **decoupled from
the trade path** (free daily bars, no MCP session, try/except — a data quirk can't break trading).
Writes `logs/regime-<account>.jsonl` (one replayable record/symbol/run) + flips in Discord.

**Turn it on** (Account B only; A is never touched):
```bash
REGIME_ENABLE=1 AGENT_MODE=DRY_RUN DEPLOY_ACCOUNT=B .venv/bin/python agent.py
```
With `REGIME_ENABLE` unset the agent is byte-identical to before. Full design + how to enable a
backtested strategy to actually trade: [`docs/DESIGN_regime.md`](docs/DESIGN_regime.md).

> **Profit harvesting / withdrawals (Account C plan):** the honest profit-payout design — how a
> future real-money Account C pays its owner back, rehearsed on paper B first — is fully specced in
> [`docs/DESIGN_harvest.md`](docs/DESIGN_harvest.md) and **built on paper B** (branch
> `feat/harvest-rehearsal`): a deposits→basis + FIFO tax ledger ([`ledger.py`](ledger.py)) rebuilt
> from Alpaca's own fill + fee records ([`fills.py`](fills.py)), a
> profit-harvest safety gate ([`harvest.py`](harvest.py)), a dual bank/wallet destination ledger
> ([`destinations.py`](destinations.py)), a Form 8949 / Schedule D year-end builder
> ([`report.py`](report.py)), and an emergency full-exit ([`flatten.py`](flatten.py)) whose every sell
> is confirmed filled and logged for tax (crypto only). All ledger-only — the actual money transfer stays simulated until C is flipped by hand.

## 🎯 The honest thesis
Out-of-sample, the EMA/RSI signal beat buy-and-hold on **0 of 7** stocks and **0 of 4** coins.
We even ran a full **ML study** (meta-labeling + adaptive exits + vol-sizing) — and it *also*
found no durable edge out-of-sample, so we shipped none of it except a **fairness** fix
(calibrated ranking). See `research/ml/README.md`. Risk Gate competes on **discipline, safety,
and transparency** — not a pretended edge. Every trade is explainable; every risk is capped;
every decision is journaled.

## 📜 License & disclaimer
Licensed under the **Apache License 2.0** — free to use, modify, and distribute, with an
explicit patent grant and no warranty (see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE)).

**This is a research/educational project with no proven trading edge, configured for paper
(simulated) trading by default. It is not financial advice. Running it with real money is done
entirely at your own risk.** Please read [`DISCLAIMER.md`](DISCLAIMER.md) before use.
