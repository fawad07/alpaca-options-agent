#!/usr/bin/env bash
# ── run.sh — the ONE launcher for Risk Gate ────────────────────────────────
# Run with no args for a menu, or:  ./run.sh <command>
#   status | compare | dashboard | trade [a|b|both] | autopilot [secs] | results | market
# Replaces the old check.sh / trade-now.sh / autopilot.sh / run_agent.sh.
set -uo pipefail
cd "$(dirname "$0")"
PY=.venv/bin/python

_fire(){ # fire one cloud workflow and watch it
  local wf="$1"; echo "▶ firing $wf ..."
  gh workflow run "$wf" || { echo "  gh not logged in?"; return 1; }
  sleep 18
  local id; id=$(gh run list --workflow="$wf" --limit 1 --json databaseId -q '.[0].databaseId')
  gh run watch "$id" --exit-status --interval 10 || true
}

status(){  # cloud runs + both journals + A-vs-B P&L
  if [ -n "${RG_NO_PULL:-}" ]; then
    echo "▶ (read-only mode: NOT pulling — local journals may lag GitHub; run './run.sh status' to sync)"
  else
    echo "▶ syncing latest from GitHub..."; git pull --rebase --autostash -q 2>/dev/null || true
  fi
  echo; echo "═══ CLOUD RUNS  (want 'success') ═══"
  echo "-- account A (trade.yml) --";   gh run list --workflow=trade.yml   --limit 3 2>/dev/null || echo "  (gh unavailable)"
  echo "-- account B (trade-b.yml) --"; gh run list --workflow=trade-b.yml --limit 3 2>/dev/null || true
  echo; echo "═══ DECISION JOURNALS ═══"
  echo "-- A --"; tail -n 5 ACTIVITY.md   2>/dev/null || echo "  (none yet)"
  echo "-- B --"; tail -n 5 ACTIVITY-B.md 2>/dev/null || echo "  (none yet)"
  echo; echo "═══ LIVE P&L — A vs B ═══"; $PY compare.py 2>/dev/null || echo "  (compare unavailable)"
}

compare(){   $PY compare.py 2>/dev/null; }
results(){   $PY results.py 2>/dev/null; }
market(){    $PY market_open.py 2>/dev/null; }
dashboard(){ echo "Dashboard → http://localhost:8095   (Ctrl-C to stop)"; $PY dashboard.py; }

scheduler(){ # local launchd autopilot health: job state + last log + Mac sleep setting (read-only)
  echo "═══ LOCAL SCHEDULER  (launchd autopilot) ═══"
  if launchctl print "gui/$(id -u)/com.riskgate.autopilot" >/dev/null 2>&1; then
    launchctl print "gui/$(id -u)/com.riskgate.autopilot" 2>/dev/null \
      | grep -iE 'state =|last exit code|program =' | sed 's/^/  /'
  else
    echo "  ⚠ job NOT loaded — bootstrap it (see docs/TROUBLESHOOTING.md § Scheduler)"
  fi
  echo "  -- last 6 log lines ($HOME/Library/Logs/riskgate-autopilot.log) --"
  tail -n 6 "$HOME/Library/Logs/riskgate-autopilot.log" 2>/dev/null | sed 's/^/    /' || echo "    (no log yet)"
  echo "  -- Mac sleep (want 'SleepDisabled 1' while plugged in) --"
  pmset -g 2>/dev/null | grep -i 'SleepDisabled' | sed 's/^/    /' || echo "    (unknown)"
}

signals(){ # what the agent would DO right now per symbol, incl. the market-hours gate (read-only, no orders)
  $PY - <<'PYEOF'
import data as D, signals as S, config as C
from datetime import datetime
from zoneinfo import ZoneInfo
et = datetime.now(ZoneInfo('America/New_York'))
mkt_open = et.weekday() < 5 and (et.hour, et.minute) >= (9, 30) and et.hour < 16
def row(sym, ac):
    try:
        df = D.fetch_bars(sym, ac)
    except Exception as e:
        print(f"  {sym:9} {ac:6} (fetch error: {type(e).__name__} — network?)"); return
    if df is None or df.empty: print(f"  {sym:9} {ac:6} no data"); return
    s = S.signal(df)
    strong = s['direction'] != 'neutral' and s['confidence'] >= C.MIN_CONFIDENCE
    if ac == 'crypto':
        would = strong and s['direction'] == 'bull'        # long-only spot, 24/7
        gate = ''
    else:
        would = strong and mkt_open                         # options entries gated to market hours
        gate = '' if mkt_open else '  [market CLOSED — no entry now]'
    tag = 'WOULD TRADE' if would else ('signal only' if strong else '—')
    print(f"  {sym:9} {ac:6} {s['direction']:7} conf {s['confidence']:.2f}  {tag:12}{gate}  ({s['reason']})")
print(f"US market: {'OPEN' if mkt_open else 'CLOSED'} (ET; ignores holidays/early-close — Alpaca rejects holiday orders harmlessly) — options trade only when OPEN; crypto 24/7")
print("OPTIONS underlyings  (Account A — bull→call, bear→put):")
for s in C.UNIVERSE: row(s, 'stock')
print("CRYPTO  (Account B — MOMENTUM, the first strategy; only BULL can buy):")
for s in C.CRYPTO_UNIVERSE: row(s, 'crypto')
import strategies as ST
print("CRYPTO  (Account B — the other strategies, from completed days):")
for s in C.CRYPTO_UNIVERSE:
    v = ST.view(s)
    print(f"  {s:9} market type: {v.regime:13} would buy: {', '.join(v.wants[:1]) or '—'}" if v.ok else f"  {s:9} no usable price data")
PYEOF
}

healthcheck(){ # MASTER: every read-only check in one shot — no trades, no servers
  echo "🛡️  Risk Gate — FULL HEALTH CHECK   ($(date '+%Y-%m-%d %H:%M %Z'))"
  echo "════════════════════════════════════════════════════════════"
  echo; echo "━━━ 1. CONNECTION & KEYS (paper account) ━━━"
  $PY tools/test_connection.py 2>&1 | sed 's/^/  /'
  echo; echo "━━━ 2. MARKET (US regular hours, ET) ━━━"; printf "  US market: "; market
  echo; echo "━━━ 3. LOCAL SCHEDULER ━━━"; scheduler
  echo; echo "━━━ 4. CLOUD RUNS + JOURNALS + A/B P&L ━━━"; RG_NO_PULL=1 status
  echo; echo "━━━ 5. SINGLE-ACCOUNT P&L ━━━"; results
  echo; echo "━━━ 6. CURRENT SIGNALS (why it is / isn't trading) ━━━"; signals
  echo; echo "════════════════════════════════════════════════════════════"
  echo "done. full command reference → docs/TROUBLESHOOTING.md"
}

# cash-out rehearsal (paper). facts/preview are read-only; execute needs --yes and acts.
#   ./run.sh cashout facts b
#   ./run.sh cashout preview b 2500
#   ./run.sh cashout execute b 2500 --yes
# The dashboard button for the same thing is OFF unless you launch with ENABLE_CASHOUT=1.
cashout(){ $PY cashout.py "$@"; }

# harvest safety gate (never trades): max-safe-harvest + per-check status for an amount.
#   ./run.sh harvest b          # snapshot (max safe now)
#   ./run.sh harvest b 2500     # gate a proposed $2,500 harvest
#   ./run.sh harvest b paid 2026 1200   # record tax paid for a year, so its reserve shrinks
harvest(){ $PY harvest.py "$@"; }

# emergency full-exit (flatten) rehearsal. preview/reconcile never trade, but they do refresh the
# local tax files from Alpaca's records. execute needs --yes and acts on PAPER.
#   ./run.sh flatten preview b             # read-only: what a full exit realizes + est tax
#   ./run.sh flatten reconcile b           # refresh the tax ledger (e.g. after an Alpaca-UI "close all")
#   ./run.sh flatten execute b --yes       # ACTS: sell everything on paper + log the tax + pause buying
#   ./run.sh flatten pause b               # the agent buys nothing (cloud too); sells and stops keep working
#   ./run.sh flatten resume b              # let the agent buy again
flatten(){ $PY flatten.py "$@"; }

# profit or loss per strategy label, from Alpaca's records (read-only)
#   ./run.sh strategies b
strategies(){ $PY strategy_results.py "$@"; }

trade(){  # force a cloud pass: a | b | both (default both)
  case "${1:-both}" in
    a) _fire trade.yml;;
    b) _fire trade-b.yml;;
    *) _fire trade.yml; _fire trade-b.yml;;
  esac
  git pull --rebase --autostash -q 2>/dev/null || true
  echo; echo "latest journal rows:"; tail -n 2 ACTIVITY.md 2>/dev/null; tail -n 2 ACTIVITY-B.md 2>/dev/null
}

autopilot(){  # local hourly backstop for the flaky GitHub scheduler (Mac must stay awake)
  local iv="${1:-3600}"
  echo "autopilot: every ${iv}s — fires account B (24/7) + account A (market hours). Ctrl-C to stop."
  echo "(tip: run  caffeinate -i ./run.sh autopilot  so the Mac doesn't sleep)"; echo
  while true; do
    local h m dow now; h=$((10#$(TZ=America/New_York date '+%H'))); m=$((10#$(TZ=America/New_York date '+%M')))
    dow=$(TZ=America/New_York date '+%u'); now=$(TZ=America/New_York date '+%Y-%m-%d %H:%M ET')
    local open=false
    if [ "$dow" -le 5 ]; then
      if [ "$h" -gt 9 ] && [ "$h" -lt 16 ]; then open=true; elif [ "$h" -eq 9 ] && [ "$m" -ge 30 ]; then open=true; fi
    fi
    echo "════ [$now] account B (crypto 24/7) ════"; _fire trade-b.yml
    if $open; then echo "════ [$now] market OPEN — account A ════"; _fire trade.yml
    else echo "════ [$now] market closed — skipping account A ════"; fi
    echo "── sleeping ${iv}s ──"; echo; sleep "$iv"
  done
}

menu(){
  echo "🛡️  Risk Gate"
  echo "  0) all         ⭐ FULL health check (everything, read-only)"
  echo "  1) status      cloud runs + journals + A/B P&L"
  echo "  2) compare     A vs B side by side"
  echo "  3) dashboard   live web UI + equity chart"
  echo "  4) trade now   force a cloud pass (A + B)"
  echo "  5) autopilot   hourly local backstop"
  echo "  6) results     single-account P&L"
  echo "  7) market      open / closed"
  echo "  8) scheduler   launchd autopilot + sleep + log health"
  echo "  9) signals     what the agent sees right now (why no trades)"
  read -r -p "  choose [0-9]: " ch
  case "$ch" in
    0) healthcheck;; 1) status;; 2) compare;; 3) dashboard;; 4) trade both;;
    5) autopilot;; 6) results;; 7) market;; 8) scheduler;; 9) signals;; *) echo "nothing chosen";;
  esac
}

case "${1:-menu}" in
  all|doctor|check|health) healthcheck;;
  status)        status;;
  compare)       compare;;
  dashboard|dash) dashboard;;
  trade)         trade "${2:-both}";;
  autopilot)     autopilot "${2:-3600}";;
  results)       results;;
  market)        market;;
  scheduler|sched) scheduler;;
  signals|signal) signals;;
  cashout)       shift; cashout "$@";;
  harvest)       shift; harvest "$@";;
  flatten)       shift; flatten "$@";;
  strategies)    shift; strategies "$@";;
  menu|"")       menu;;
  *) echo "usage: ./run.sh [all|status|compare|dashboard|trade [a|b|both]|autopilot [secs]|results|market|scheduler|signals|cashout <facts|preview|execute> [b] [amount]|harvest [b] [amount]|flatten <preview|reconcile|execute|pause|resume> [b] [--yes]|strategies [b]]";;
esac
