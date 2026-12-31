# 🛡️ Risk Gate: Command Cheatsheet

Run these in a terminal, from the project folder. Everything here is **paper money**.

- **Account A:** options only. Trades when the US stock market is open.
- **Account B:** crypto only (BTC, ETH, PAXG, LINK), all day, every day. The practice version of the future
  real-money Account C.

## ⭐ The one main command

```bash
./run.sh all
```

Checks everything in about 20 seconds and never trades. Start here. Prefer a menu? Run `./run.sh` and pick a number
(careful: `4` and `5` start real runs on the paper accounts).

**Find what you need**

| Section | Use it to |
|---|---|
| [1. Starting up](#1-starting-up) | get the bot and dashboard running |
| [2. Daily checks](#2-daily-checks) | see how things are going |
| [3. Trading now](#3-trading-now) | start a run yourself |
| [4. Pausing and stopping](#4-pausing-and-stopping) | stop buying, or sell everything |
| [5. Troubleshooting](#5-troubleshooting) | fix something that looks wrong |
| [6. Money out and tax](#6-money-out-and-tax-account-b-practice) | practice withdrawals, see tax estimates |
| [7. Strategies and labels](#7-strategies-and-labels-account-b) | look up what a label means |
| [8. Account C](#8-account-c-real-money-switched-off) | read about real money (switched off) |

**What the marks mean:** 👀 never trades · ⚡ can buy, sell or change something

---

## 1. Starting up

**The bot starts itself.** The Mac's timer starts the runs every hour: B always, A only in market hours (on the hour,
9 AM to 2 PM Central). The Mac must be on, awake, plugged in and logged in. After a restart, just log in.

| | I want to… | Command |
|---|---|---|
| 👀 | Check that everything is ready | `./run.sh all` |
| 👀 | Check that the Mac's timer is on | `./run.sh scheduler` |
| 👀 | Check the Alpaca connection | `.venv/bin/python tools/test_connection.py` |
| 👀 | Open the dashboard | `./run.sh dashboard`, then go to http://localhost:8095 (Ctrl-C to stop) |

**Backup timer.** You normally don't need this, because it does the same job as the Mac's timer. Running both starts
extra runs. Press Ctrl-C to stop it.

| | I want to… | Command |
|---|---|---|
| ⚡ | Start runs every hour from this window | `./run.sh autopilot` |
| ⚡ | Use a different gap, in seconds | `./run.sh autopilot 1800` |
| ⚡ | Keep the Mac awake while it runs | `caffeinate -i ./run.sh autopilot` |

---

## 2. Daily checks

| | I want to… | Command |
|---|---|---|
| 👀 | Check everything | `./run.sh all` |
| 👀 | Get the newest journals and cloud runs | `./run.sh status` |
| 👀 | Compare A and B | `./run.sh compare` |
| 👀 | See Account A's results | `./run.sh results` |
| 👀 | See profit or loss per strategy on B | `./run.sh strategies b` |
| 👀 | See what the bot would do right now | `./run.sh signals` |
| 👀 | See if the stock market is open | `./run.sh market` (doesn't know about holidays) |

---

## 3. Trading now

Runs happen on their own, so you rarely need these. Each one starts a real run on the paper account.

| | I want to… | Command |
|---|---|---|
| ⚡ | Run Account B now | `./run.sh trade b` |
| ⚡ | Run Account A now (only trades in market hours) | `./run.sh trade a` |
| ⚡ | Run both now | `./run.sh trade` |

---

## 4. Pausing and stopping

| | I want to… | Command |
|---|---|---|
| ⚡ | Stop B from buying (sell rules and stops keep working) | `./run.sh flatten pause b` |
| ⚡ | Let B buy again | `./run.sh flatten resume b` |
| 👀 | See what selling everything would do | `./run.sh flatten preview b` |
| ⚡ | **Sell everything on B** (paper), log the tax, pause buying | `./run.sh flatten execute b --yes` |

- After a sell-everything, the bot buys nothing until you run `./run.sh flatten resume b`.
- Every sale is confirmed with Alpaca. One that was refused or hasn't filled shows ✖ and isn't recorded as sold.
- **If the bot itself is broken:** use *Close all positions* on Alpaca's website. That doesn't pause the bot, so also
  run `./run.sh flatten pause b`, then `./run.sh flatten reconcile b` to update the tax records.
- **To stop one strategy from buying,** remove its name from Account B in `accounts.py`.

---

## 5. Troubleshooting

**Run `./run.sh all` first**, then find the problem here. More detail: [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).

| Problem | Try this |
|---|---|
| No new runs | `./run.sh scheduler`. Then check that the Mac is on, awake, plugged in and logged in |
| The timer says "job NOT loaded" | Turn it back on with the first command below |
| The timer log says a run "FAILED" | `gh auth status` shows whether you're still logged in to GitHub |
| Journals or numbers look old | `./run.sh status` downloads the newest ones |
| A run failed | `gh run list --limit 10` to find its number, then `gh run view NUMBER --log-failed` |
| The bot isn't buying | `./run.sh signals` shows why. Also check the journal for `PAUSED` |
| Can't connect to Alpaca | `.venv/bin/python tools/test_connection.py` |
| The dashboard says its port is in use | `lsof -i :8095` shows what's using it. Often it's a dashboard still open in another window: press Ctrl-C there |

Turn the Mac's timer back on:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.riskgate.autopilot.plist
```

See the timer's recent history:

```bash
tail -n 20 ~/Library/Logs/riskgate-autopilot.log
```

Run the project's tests (no network, no trades):

```bash
.venv/bin/python -m unittest discover -s tests
```

---

## 6. Money out and tax (Account B, practice)

No real money moves. Tax figures are **estimates, not tax advice**, so confirm them with a tax pro. The tax records
cover crypto only.

**Practice a withdrawal**

| | I want to… | Command |
|---|---|---|
| 👀 | See equity, free cash and profit | `./run.sh cashout facts b` |
| 👀 | See what taking out $2,500 would do | `./run.sh cashout preview b 2500` |
| ⚡ | Record it (sells only if needed) | `./run.sh cashout execute b 2500 --yes` |
| ⚡ | Show the 💸 button on the dashboard | `ENABLE_CASHOUT=1 ./run.sh dashboard` |

- Add `--rate 0.30` to try a different tax rate (24% if you leave it out).
- A recorded withdrawal goes in `withdrawals-B.csv` and makes B trade with less. To undo that effect, set B's
  `withdrawn` back to `0` in `cashout_state.json`. Account A is never affected.

**Practice taking out profit** (the plan for Account C: [`docs/DESIGN_harvest.md`](docs/DESIGN_harvest.md))

| | I want to… | Command |
|---|---|---|
| 👀 | See the most that passes every check | `./run.sh harvest b` |
| 👀 | Check a certain amount | `./run.sh harvest b 2500` |
| ⚡ | Write down tax you paid (year, then amount) | `./run.sh harvest b paid 2026 1200` |

**Tax records**

| | I want to… | Command |
|---|---|---|
| 👀 | Update them from Alpaca | `./run.sh flatten reconcile b` |
| 👀 | Make the year-end tax report | `.venv/bin/python report.py b` |

- `harvest`, `flatten preview`, `flatten reconcile` and the report never trade, but they rebuild `lots-B.csv` and
  `disposals-B.csv` from Alpaca's records. Don't edit those two by hand.
- The tax files stay on this Mac because the project is public. **Back up** your `form8949-*.csv` and
  `deposits-*.csv` yourself.

---

## 7. Strategies and labels (Account B)

Six strategies can buy on B. Each coin carries the label of the one that bought it, and keeps that strategy's sell
rule until it's sold. None has a proven edge. Every one also sells at a 15% loss.

| Label | Buys when | Sells at a gain |
|---|---|---|
| `MOMENTUM` | uptrend, not overheated | +30% |
| `BREAKOUT` | prices were squeezed, then close above the 20-day high | +30% |
| `DIP` | sideways market, low and oversold | back at the 20-day average |
| `GRID` | calm sideways market, near the bottom of its range | near the top of the range |
| `UNCLEAR` | no clear market type | +10% |
| `DOWNTREND` | falling market, RSI climbs back above 30 | +20% |
| `CASH` | not a strategy: the bot isn't holding that coin | - |

**In the journal and on Discord**
- `BOUGHT 8.5523 ETH/USD [UNCLEAR]`: the UNCLEAR strategy bought ETH.
- `SOLD ETH/USD [UNCLEAR] +10%`: the bot sold it.
- `STOP SOLD`: Alpaca's own stop sold it between runs. The next run reports it.
- `coins: BTC=CASH, ETH=UNCLEAR`: no BTC held; holding ETH that the UNCLEAR strategy bought.
- `NO DATA`: the bot couldn't get usable prices for that coin.
- `MOMENTUM?`: the label couldn't be read, so MOMENTUM's sell rule is used.

**Daily loss stop (A and B):** nothing new is bought while the account is down 5% or more since the last market close.
Anything already held keeps its normal sell rules.

---

## 8. Account C (real money, switched off)

A copy of B with a live switch, an emergency stop, limits of $100 per buy and $300 per day, a typed confirmation and a
block on cash-outs. Setup steps and warnings: [`docs/ACCOUNT_C.md`](docs/ACCOUNT_C.md).
