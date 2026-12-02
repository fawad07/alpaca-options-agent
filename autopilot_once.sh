#!/bin/bash
# ── autopilot_once.sh ──────────────────────────────────────────────────────
# ONE autopilot pass, fired by launchd (see deploy/com.riskgate.autopilot.plist).
# The persistent, hands-off replacement for the foreground `./run.sh autopilot`
# loop, and the thing that finally liquidates B's legacy options: the
# self-healing liquidate in agent.run_live only closes options while the ET
# market is open, so it needs a run that LANDS in the 9:30–16:00 ET window.
# launchd fires this hourly and it computes ET itself — so it never misses the
# window the way a human on Central time keeps doing.
#
#   • account B (crypto, 24/7) every time
#   • account A (options) only during ET market hours
#
# TCC-safe by design: it NEVER touches ~/Desktop (a macOS-protected folder that
# launchd can't read). It talks to GitHub with an explicit `-R <repo>`, so it
# needs no local checkout, no cd, no git. That's why this file is also COPIED to
# ~/.riskgate/ for launchd to run — the repo lives under the protected Desktop.
#
# Manual test:  ./autopilot_once.sh
set -uo pipefail
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

REPO="fawad07/alpaca-options-agent"
TS="$(TZ=America/New_York date '+%Y-%m-%d %H:%M ET')"
h=$((10#$(TZ=America/New_York date '+%H')))
m=$((10#$(TZ=America/New_York date '+%M')))
dow=$(TZ=America/New_York date '+%u')      # 1=Mon … 7=Sun

open=false
if [ "$dow" -le 5 ]; then
  if   [ "$h" -gt 9 ] && [ "$h" -lt 16 ]; then open=true
  elif [ "$h" -eq 9 ] && [ "$m" -ge 30 ]; then open=true
  fi
fi

fire(){ # dispatch one cloud workflow by explicit repo (no local files needed)
  local wf="$1"
  if gh workflow run "$wf" -R "$REPO" >/dev/null 2>&1; then
    echo "[$TS] fired $wf"
  else
    echo "[$TS] !! gh workflow run $wf FAILED (gh auth / keychain / network?)"
  fi
}

echo "──── autopilot_once @ $TS  (ET market open = $open) ────"
fire trade-b.yml                              # account B: crypto, 24/7
if $open; then
  fire trade.yml                              # account A: options, market hours only
else
  echo "[$TS] ET market closed — skipping account A"
fi
echo "──── done @ $(TZ=America/New_York date '+%H:%M:%S ET') ────"
echo
