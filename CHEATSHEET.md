# 🛡️ Risk Gate — Command Cheatsheet

Everything runs through **`./run.sh`**. Run it with no arguments to get a menu,
or pass a command directly. All of this is **paper money** — nothing here can
touch real funds.

Two accounts:
- **A** = stable, options-only (the clean research account — never withdrawn from)
- **B** = crypto-only since 2026-11-27 (BTC/ETH/PAXG/LINK; on 2026-12-28 PAXG, i.e. gold, replaced SOL and LINK replaced LTC); the 24/7 paper mirror of the future
  real-money Account C. (Was options + crypto before the switch.)

---

## Everyday checks (read-only, safe to run anytime)

```bash
./run.sh status      # cloud runs + both journals + A-vs-B P&L  (the big overview)
./run.sh compare     # A vs B side by side
./run.sh results     # single-account P&L
./run.sh market      # is the stock market open or closed right now?
```

## See it in a browser

```bash
./run.sh dashboard   # live web UI + equity chart → http://localhost:8095  (Ctrl-C to stop)
```

## Make the agent trade now (forces a cloud run)

```bash
./run.sh trade b     # just Account B (crypto trades 24/7)
./run.sh trade a     # just Account A (only does anything when the market is open)
./run.sh trade both  # both  (same as: ./run.sh trade)
```

## Keep it running on its own (local backstop)

```bash
./run.sh autopilot            # fires every hour: B always, A only in market hours
./run.sh autopilot 1800       # same, but every 1800s (30 min) — pass any number of seconds
caffeinate -i ./run.sh autopilot   # ↑ but stops the Mac from sleeping while it runs
```
Ctrl-C to stop autopilot. Your Mac must stay awake for it to keep firing.

---

## 🔀 Regime switcher (Account B, opt-in — OFF by default)

Reads the market regime each run and picks the strategy that fits (momentum / mean-reversion /
breakout / grid / defensive), then **logs it and pings Discord only when the regime flips**. It
does **not** change what trades — momentum (the backtested rule) stays the only executor; the
rest are announced-only until backtested. With the flag unset, the agent is identical to before.

```bash
# Dry run with the switcher ON (decides + logs + Discord; no new trade behaviour):
REGIME_ENABLE=1 AGENT_MODE=DRY_RUN DEPLOY_ACCOUNT=B .venv/bin/python agent.py

# To run it live on B, set REGIME_ENABLE=1 in .env (or the trade-b.yml GitHub Actions env).
```
- Reads `logs/regime-B.jsonl` for the full replayable decision trail (one row per coin per run).
- Account **A is never touched** by the switcher.
- Full design + how to let a *backtested* strategy actually trade: `docs/DESIGN_regime.md`.

---

## 💸 Cash-out rehearsal (Account B only, paper)

Practice withdrawing money the honest way: it shows the facts + an **estimated**
tax, then you decide. It never says an amount is "safe" and never gives tax advice.

```bash
./run.sh cashout facts   b          # read-only snapshot: equity, free cash, profit, etc.
./run.sh cashout preview b 2500     # read-only: what $2,500 would do (sell anything? tax? after-tax?)
./run.sh cashout execute b 2500 --yes   # ACTS: records the withdrawal (sells only if needed)
```

- `facts` and `preview` change **nothing** — run them as much as you like.
- `execute` needs `--yes` and actually records it to the ledger (`withdrawals-B.csv`).
- Add `--rate 0.30` to any of them to try a different tax rate (default assumed **24%**).
- A withdrawal here shrinks what the agent trades on B (it sizes off *working equity* =
  actual equity − total withdrawn). Account A is never affected.

**Dashboard version** (the 💸 button) is **off by default**. Turn it on just for that launch:
```bash
ENABLE_CASHOUT=1 ./run.sh dashboard
```

**Undo the current rehearsal's effect on the agent:** set B's `withdrawn` back to `0`
in `cashout_state.json`. That puts B back to sizing off its full equity.

---

## 🌾 Profit harvest + 🧯 emergency flatten (Account B, paper — Account C rehearsal)

Part of the Account C payout plan, rehearsed on paper B (see [`docs/DESIGN_harvest.md`](docs/DESIGN_harvest.md)).
Only `flatten execute` trades (on paper); nothing here ever moves real money. Tax figures are
**estimates, not tax advice**, and cover **crypto only** (options are counted and reported as left out).

```bash
./run.sh harvest b              # never trades: MAX SAFE HARVEST now (profit-only/cushion/floor/tax checks)
./run.sh harvest b 2500         # never trades: would a $2,500 harvest pass every safety check?

./run.sh flatten preview b      # never trades: what selling EVERYTHING would realize + estimated tax
./run.sh flatten reconcile b    # refresh the tax ledger, e.g. after Alpaca's own "Close all positions"
./run.sh flatten execute b --yes  # ACTS on paper: sell all → cash, each sell logged in the tax ledger
```

- **Flatten** is the deliberate "sell it all" lever. It is NOT gated (flattening is your choice). It
  confirms every sale with Alpaca; a sale that was refused or hasn't filled is shown with ✖ and is **not**
  recorded as sold.
- **The tax ledger is rebuilt from Alpaca's own records** each time you run `harvest`, `flatten` or
  `report.py`: real prices, dates and fees. It doesn't matter how a sale happened.
- The **real bot-independent kill switch** is Alpaca's own UI → *Close all positions* (works even if the
  bot is down). Afterwards run `./run.sh flatten reconcile b` to bring the tax ledger up to date.
- `harvest`, `preview` and `reconcile` never trade, but they do rewrite the local tax files
  (`lots-B.csv`, `disposals-B.csv`). Don't edit those two by hand. They're git-ignored because this repo is
  public, so **back up** your `form8949-*.csv` and `deposits-*.csv` yourself.
- Tests (no network, no trades): `.venv/bin/python -m unittest discover -s tests`

---

## Quick reference

| I want to… | Command |
|---|---|
| See everything at a glance | `./run.sh status` |
| Compare A vs B | `./run.sh compare` |
| Open the web dashboard | `./run.sh dashboard` |
| Trade Account B now | `./run.sh trade b` |
| Trade Account A now | `./run.sh trade a` |
| Trade both now | `./run.sh trade` |
| Run on a timer | `./run.sh autopilot` |
| Check a withdrawal (safe) | `./run.sh cashout preview b <amount>` |
| Record a withdrawal | `./run.sh cashout execute b <amount> --yes` |
| Max safe harvest right now | `./run.sh harvest b` |
| Preview selling everything | `./run.sh flatten preview b` |
| Emergency flatten (paper) | `./run.sh flatten execute b --yes` |
| Year-end tax report | `.venv/bin/python report.py b` |
| Try the regime switcher (dry) | `REGIME_ENABLE=1 AGENT_MODE=DRY_RUN DEPLOY_ACCOUNT=B .venv/bin/python agent.py` |
| Is the market open? | `./run.sh market` |

Tip: just run **`./run.sh`** with nothing after it for a numbered menu.
