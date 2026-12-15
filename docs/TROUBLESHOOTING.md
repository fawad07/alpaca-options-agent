# Risk Gate — Troubleshooting & Command Reference

Every command you need to check or debug the system, grouped by subsystem.
Everything here is **read-only** unless explicitly marked **(ACTS)** or **(sudo — you run it)**.
All paths are relative to the repo root (`~/Desktop/alpaca-options-agent`); run commands from there.

---

## ⭐ The one master command — run everything at once

```bash
./run.sh all
```

Runs **all** the read-only checks below in sequence and prints one consolidated report:
connection & keys → market hours → local scheduler → cloud runs + journals + A/B P&L →
single-account P&L → current signals. **It fires no trades and starts no servers** — safe to
run anytime. (Aliases: `./run.sh doctor`, `./run.sh check`, `./run.sh health`, or option `0` in `./run.sh`.)

Start here. If something looks wrong, jump to the matching section below to dig in.

---

## 🗂️ Quick-reference cheat sheet — every command at a glance

Safety key: **RO** = read-only · **ACTS** = fires a trade / moves the paper ledger · **SRV** = starts a blocking server · **sudo** = you run it (needs your password). Jump to the numbered section for detail.

| Command | What it does | | § |
|---|---|---|---|
| `./run.sh all` | ⭐ master — run **every** read-only check in one report | RO | ⭐ |
| `./run.sh` | interactive menu (options 0–9) | RO | — |
| `.venv/bin/python tools/test_connection.py` | verify paper keys in `.env` (equity + options level) | RO | 1 |
| `./run.sh market` | US market OPEN/CLOSED (ET, Central-safe) | RO | 2 |
| `gh run list --workflow=trade-b.yml --limit 8` | recent cloud runs (want `success`); swap `trade.yml` for A | RO | 3 |
| `gh run view --log-failed` | failing step's log for the latest run | RO | 3 |
| `./run.sh scheduler` | launchd autopilot state + sleep + last log lines | RO | 4 |
| `tail -n 20 ~/Library/Logs/riskgate-autopilot.log` | full recent autopilot log | RO | 4 |
| `sudo pmset -c disablesleep 1` | keep Mac awake lid-closed (revert: `-a disablesleep 0`) | sudo | 4 |
| `tail -n 15 ACTIVITY-B.md` | last 15 Account B decisions (use `ACTIVITY.md` for A) | RO | 5 |
| `./run.sh compare` | Account A vs B side by side | RO | 6 |
| `./run.sh results` | single-account P&L summary | RO | 6 |
| `./run.sh status` | sync + cloud runs + journals + A/B P&L | RO | 6 |
| `./run.sh dashboard` | live web UI + equity chart at :8095 | SRV | 7 |
| `./run.sh signals` | per-symbol bull/bear/neutral + WOULD-TRADE (why no trades) | RO | 8 |
| `.venv/bin/python research/backtest_regimes.py` | multi-regime strategy study (regenerates `img/`) | RO | 8,10 |
| `./run.sh cashout facts b` | bankable profit on B (read-only) | RO | 9 |
| `./run.sh cashout preview b 2500` | preview banking $2,500 (executes nothing) | RO | 9 |
| `./run.sh cashout execute b 2500 --yes` | **actually** banks $2,500 on paper B | ACTS | 9 |
| `git pull --rebase --autostash` | sync frozen/stale local numbers from GitHub | RO | 11 |
| `./run.sh trade b` | force an immediate B cloud run and watch it (`a`/`both` too) | ACTS | 12 |
| `gh workflow run trade-b.yml` | dispatch the B workflow without watching | ACTS | 12 |

---

## 1. Connection & keys (paper account)

```bash
.venv/bin/python tools/test_connection.py
```
Confirms your Alpaca **paper** keys in `.env` work: prints account equity and options level, places no trades. If it says "No API key found", copy `.env.example` to `.env` and paste your paper keys.

```bash
.venv/bin/python -c "import config as C; print('mode:', C.MODE, '| endpoint:', C.ALPACA_PAPER_URL, '| key set:', bool(C.ALPACA_API_KEY))"
```
Quick check of the run mode (`DRY_RUN` vs `LIVE_PAPER`), that the endpoint is the **paper** API, and that a key is loaded — without printing the key.

---

## 2. Market hours (ET — note your Mac is on Central time)

```bash
.venv/bin/python market_open.py
```
Prints `OPEN` or `CLOSED` for US regular hours (9:30–16:00 **ET**), timezone-safe regardless of your clock. Options (Account A) only trade when this says OPEN; crypto (Account B) trades 24/7.

> ⚠️ **Your Mac clock is Central.** ET = your clock **+ 1 hour**. The real trading window is your local **8:30 AM – 3:00 PM**. If you think "it's still market hours" at 3:30 PM local, ET is already 4:30 PM = **closed**.

---

## 3. Cloud autonomy — GitHub Actions (where trades actually run)

```bash
gh run list --workflow=trade-b.yml --limit 8
```
Recent Account **B** (crypto) runs — you want `completed / success`. Swap `trade-b.yml` for `trade.yml` (Account A), `snapshot.yml` / `snapshot-b.yml` (daily track-record snapshots).

```bash
gh run view --log-failed
```
Shows the failing step's log for the most recent run (drop `--failed` for the full log). Use when a run shows `failure`.

```bash
gh run list --workflow=trade-b.yml --limit 1 --json conclusion,createdAt,event -q '.[0]'
```
One-line status of the latest B run (conclusion + when + what triggered it: `schedule` vs `workflow_dispatch`).

---

## 4. Local scheduler — launchd autopilot, sleep, logs

```bash
./run.sh scheduler
```
One-shot health of the hands-off scheduler: whether the launchd job is loaded, its last exit code, the last 6 log lines, and whether the Mac is set to stay awake. **This is the thing that fires the hourly runs.**

```bash
tail -n 20 ~/Library/Logs/riskgate-autopilot.log
```
Full recent autopilot log — each hour should show `fired trade-b.yml` (and `trade.yml` in market hours).

```bash
launchctl print gui/$(id -u)/com.riskgate.autopilot | grep -iE 'state|last exit'
```
Is the job loaded and what did it exit with (`state = running/waiting`, `last exit code = 0`).

**Reload after editing the script** (3 steps — copy, then restart the job):
```bash
cp autopilot_once.sh ~/.riskgate/autopilot_once.sh
```
```bash
launchctl bootout gui/$(id -u)/com.riskgate.autopilot 2>/dev/null; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.riskgate.autopilot.plist
```
```bash
launchctl kickstart -k gui/$(id -u)/com.riskgate.autopilot
```
First copies the canonical script into place, then rebootstraps the agent, then runs it once now.

**Keep the Mac awake lid-closed (sudo — you run these):**
```bash
pmset -g | grep -i SleepDisabled
```
Shows `SleepDisabled 1` when sleep is off (read-only). To enable / revert:
```bash
sudo pmset -c disablesleep 1
```
```bash
sudo pmset -a disablesleep 0
```
`disablesleep` is system-wide, so keep the Mac **plugged in and open-air** (it runs warm). Revert with the second command when you don't need hands-off runs.

> The autopilot does **not** `git pull`, so your **local** repo falls behind what's on GitHub. That's expected — see §11 to sync.

---

## 5. Decision journals (what the agent decided, every run)

```bash
tail -n 15 ACTIVITY-B.md
```
Last 15 Account **B** runs in a readable table (equity, open positions, what it did). Use `ACTIVITY.md` for Account A. `open` positions and a `no signal` note each run means it looked and found nothing actionable.

```bash
git pull --rebase --autostash -q && tail -n 3 ACTIVITY.md ACTIVITY-B.md
```
Syncs the latest journals from GitHub first (the cloud writes them), then shows the newest rows from both. Use this if the journals look frozen — your local copy is just stale.

---

## 6. P&L & the A-vs-B comparison

```bash
./run.sh compare
```
Account A vs B side by side: equity, realized/unrealized P&L, positions.

```bash
./run.sh results
```
Single-account P&L summary.

```bash
./run.sh status
```
Everything at once for the live accounts: syncs from GitHub, then cloud-run status + both journals + the A/B P&L.

---

## 7. Live dashboard (web UI) — **(starts a server; Ctrl-C to stop)**

```bash
./run.sh dashboard
```
Launches the local dashboard at <http://localhost:8095> with the equity chart. This **blocks** the terminal until you Ctrl-C (that's why `./run.sh all` doesn't include it).

```bash
lsof -ti:8095
```
If the dashboard says the port is in use, this prints the PID holding `:8095`. To free it (review the PID first): `kill $(lsof -ti:8095)`.

---

## 8. Current signals — why it is / isn't trading

```bash
./run.sh signals
```
Shows, right now, the `bull`/`bear`/`neutral` call + confidence for each of the 8 options underlyings (Account A) and the 4 coins (Account B). It prints the **market state** and tags each row **WOULD TRADE** / **signal only** / **—**, applying the agent's real gates: options only enter during market hours (so after-hours they read *signal only [market CLOSED]*), and **crypto is long-only** so only `bull` can trade. This is the first thing to run when you ask "why hasn't B traded?"

```bash
.venv/bin/python research/backtest_regimes.py
```
Puts a quiet B in context: shows how the long-only momentum strategy behaves across bull/bear regimes (see §10) — i.e. that sitting out a downtrend is by design, not a fault.

---

## 9. Cash-out rehearsal (paper) — preview is read-only; execute **(ACTS)**

```bash
./run.sh cashout facts b
```
Read-only: shows Account B's bankable profit and what a withdrawal would do.
```bash
./run.sh cashout preview b 2500
```
Read-only preview of banking $2,500 (issues a one-time nonce, executes nothing).
```bash
./run.sh cashout execute b 2500 --yes
```
**(ACTS)** Actually realizes/banks $2,500 on paper Account B. Only runs with `--yes`. Off in the dashboard unless launched with `ENABLE_CASHOUT=1`.

---

## 10. Research / backtests (read-only analysis)

```bash
.venv/bin/python research/backtest_regimes.py
```
The multi-regime crypto strategy study (momentum-long vs dip-buying vs short across 2016→now). Regenerates the figures in `research/img/` used in `PAPER_A_vs_B.md §9`.

```bash
.venv/bin/python research/backtest_crypto.py
```
Long-only crypto spot backtest with walk-forward out-of-sample validation (writes `research/BACKTEST_crypto.md`).

```bash
.venv/bin/python research/backtest_signal.py
```
Options out-of-sample honesty check (the Account A signal).

---

## 11. Git sync — "the numbers look frozen / 5 days old"

```bash
git pull --rebase --autostash
```
Pulls the latest cloud-written journals, CSVs, and snapshots into your local repo. **Almost every "it stopped updating" is just this** — the autopilot can't `git pull` on its own, so the local checkout lags behind GitHub while the cloud keeps running fine.

```bash
git status --short && git log --oneline -5
```
What's changed locally and the 5 most recent commits (cloud journal commits included).

---

## 12. Force a manual trade pass — **(ACTS: fires real cloud runs)**

```bash
./run.sh trade b
```
**(ACTS)** Forces an immediate Account **B** cloud run and watches it. Use `a` for Account A (only does anything in market hours), or `both`. This dispatches the real GitHub workflow — it's how you trigger a run off-schedule.

```bash
gh workflow run trade-b.yml
```
**(ACTS)** Lower-level equivalent: dispatches the B workflow without watching it.

---

### Reminders
- **Paper only.** The agent is hard-wired to Alpaca paper; none of these move real money (cash-out is a paper ledger entry).
- **sudo commands are yours to run** — the `pmset` ones need your password.
- When in doubt, start with **`./run.sh all`** and let it point you to the section that's unhappy.
