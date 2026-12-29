# Account C: real money

**Status: built and switched off.** Nothing trades real money until the owner does every step below by hand.
The assistant doesn't add keys, turn on the switch or start a real-money run.

C is a copy of Account B: the same coins, six strategies, labels, sell rules, 6 slots and 5% daily loss stop.
**None of the strategies has a proven edge.** Only use money you can afford to lose.

## The five protections
| Protection | What it does |
|---|---|
| Live switch | Real money needs `DEPLOY_ACCOUNT=C`, `ENABLE_LIVE_C=1`, the typed confirmation and C's own keys, all at once. Alpaca must also confirm the account type matches. |
| Emergency stop | Set `KILL_LIVE_C=1`, or add a file named `KILL_LIVE_C` to the repo. C does nothing from its next run on. |
| Spending limits | At most $100 per buy and $300 of buys per day (New York time). If today's spending can't be read, nothing is bought. |
| Typed confirmation | The cloud run has no schedule. It starts only by hand, after typing `LIVE-C`. |
| Cash-out block | The paper cash-out tool refuses to preview or run on C. |

The checks are in `live_gate.py` and the tests are in `tests/test_account_c.py`.

## Good to know
- **The emergency stop also stops selling.** Stop orders already at Alpaca still work, but the bot won't take
  profits. To sell everything, use *Close all positions* on the Alpaca site.
- **Buys aim for $98**, because a market order can fill a little higher than the last price. A jump of more than
  2% in those seconds could still go slightly over $100.
- **The -15% stop is not a guarantee.** In a very fast fall the price can pass the stop order's limit.
- **Runs are by hand, so profits are taken only when you start a run.** Only the stop orders work in between.
- **If a run prints `NO STOP IN PLACE` or `stop placed next run`, start another run right away.** Nothing else will
  add the missing stop.
- **Dollar deposits and withdrawals don't count as gains or losses** in the daily loss stop. If they can't be read,
  C buys nothing that run. Coins moved to or from a wallet are not covered: on those days the stop can be wrong.
- **This repo is public**, so the cloud run refuses to start here: its logs and journal would show your real
  balance and trades. C needs a private repo.

## Before real money, in this order
1. Let B run long enough to include a losing stretch, then read `./run.sh strategies b`.
2. **Turn B into C, still on paper.** No new paper account is needed. Pause B's cloud workflow and hourly
   scheduler, then rename B's two keys in `.env` from `ALPACA_B_...` to `ALPACA_LIVE_...`. Leave `ENABLE_LIVE_C`
   unset. In `cashout_state.json`, copy B's entry and name the copy `C`. C then runs B's paper account, reads the labels on the coins B already holds, and the dollar limits
   apply to new buys. Run it with:
   `DEPLOY_ACCOUNT=C AGENT_MODE=LIVE_PAPER .venv/bin/python cron_once.py`
3. Test the emergency stop during that rehearsal.
4. Fund your real Alpaca account with a small amount. A paper account can't hold real money, so this step switches
   C from B's paper keys to your real account's keys.
5. In a private copy of the repo, set the two secrets with the real keys, then the variable `ENABLE_LIVE_C=1`.
   In that copy's `cashout_state.json`, set C's `contributed` to the dollars you really put in and `withdrawn` to 0,
   and raise `contributed` with every deposit. Discord shows no percentage for C until C has an entry there.
6. Start the `risk-gate-agent-C-REAL-MONEY` workflow, type `LIVE-C`, and check every fill on the Alpaca site.
