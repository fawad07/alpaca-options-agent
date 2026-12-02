# Design: Manual-Approval Mode ("agent proposes, you approve")

**Status: 🅿️ PARKED / DECLINED (2026-11-07).** User decided against an approval gate — a
click-to-confirm step isn't "purely automatic," and the goal is a fully-auto agent (same as
A and B) that will later run on live Account C with no human in the loop. This spec is kept
for history only; nothing was built. The remaining question is not "how to add a human" but
"what makes it safe to let a robot trade **real money** with no human" — see the live-C notes
in memory and below.

---

**Original spec below (SPEC ONLY — not built, not pursued):** A mode where the agent does all
its usual thinking but **stops before placing the order**: it writes down the trade
it *wants* to make, and nothing happens until **you click Approve**. On reject (or if
you ignore it), nothing is placed. Built first on paper; later the *same* mode can point
at a live account with you as the final click.

## Guiding principle (unchanged)
> It shows the facts and does the math. **You decide.** It never says a trade is "good."
> In this mode that principle becomes literal: the agent's output is a *proposal*, not
> an action. No buy/sell advice, no edge claim — it lays out what it would do and why,
> and hands you the decision.

## Why this mode exists
Two honest jobs:
1. **A safety bridge to real money.** Full-auto on live funds is the scary leap. This is
   the stepping stone: the agent proposes a *real* trade, you see it, you approve it by
   hand. All the live plumbing, none of the "robot fired while I was asleep" risk.
2. **It builds your judgment and a visible record.** You watch every decision the agent
   makes and why, and choose. You learn the strategy from the inside before trusting it.

---

## 1. The flow (one proposed trade)

```
Agent runs (same signals, same risk gates as today)
        │
        ▼
Instead of placing the order → writes a PENDING PROPOSAL + a one-time token
        │
        ▼
You review it  (dashboard panel, or  ./run.sh approvals)
        │
    ┌───┴───┐
 Approve   Reject / ignore
    │          │
    ▼          ▼
Places the  Nothing happens;
PAPER order proposal expires
 + logs it
```

- **Nothing is placed without an explicit Approve.** Reject is the default outcome.
- Proposals **expire** (see §4) — a trade the agent liked 20 minutes ago may be stale, so
  an old proposal auto-cancels rather than firing late.

## 2. What a proposal shows you (so you can actually decide)

Each pending proposal is a plain-language card:

| Field | Example | Why it's there |
|---|---|---|
| Account | B (paper) | which account it hits |
| Action | **BUY** 2× AAPL $185 call, exp 2026-11-21 | the actual order |
| Est. cost | ~$640 | what it ties up |
| Why | "momentum signal #3 of 5 ranked" | the agent's reason, not a recommendation |
| Risk gate | ✅ passed (size ok, cap ok) | proof it cleared the same gates as auto |
| Sizing basis | working equity $99,727 | honest sizing number, not raw balance |
| Expires | in 15 min | after which it auto-cancels |

It never adds "this looks good." It states facts; the judgment is yours.

## 3. Where it plugs in (small, isolated)

A per-account mode flag, e.g. `APPROVAL_MODE` (default **off** → accounts stay full-auto):

- **`agent.py`** — at the single point where it currently *places* an order, it branches:
  auto → place now (today's behavior, untouched); approval → write a proposal + token, stop.
- **No change** to signals, ranking, or risk gates — those run identically. Only the final
  "place it" step is gated.

## 4. Pieces to build (when greenlit)

| Piece | Job |
|---|---|
| `proposals.json` | The pending queue: each proposal + its one-time token + expiry timestamp. |
| `approvals.py` | Engine: `list`, `approve <id>`, `reject <id>`. Approve = paper-guard → re-check the trade is still valid → place the paper order → log. Reject/expire = discard. |
| `proposals-{acct}.csv` | Audit ledger: every proposal, and what you did with it (approved/rejected/expired). |
| `agent.py` (edit) | The branch above: in approval mode, write a proposal instead of placing. |
| `dashboard.py` + `.html` | An "⏳ Pending approvals" panel: the cards, Approve/Reject buttons (POST-only, single-use token — same hardening as the cash-out confirm). |
| `run.sh` | `./run.sh approvals` (list), `./run.sh approve <id>`, `./run.sh reject <id>`. |

## 5. Safety guardrails (same shape as cash-out)

- **Off by default** (`APPROVAL_MODE` unset) — existing accounts keep behaving exactly as today.
- **Nothing executes without Approve** — reject/ignore/expire all = no trade.
- **Approve is POST-only, token-gated, single-use** — a stray click or page prefetch can't
  place a trade; the token a proposal issued must be echoed back exactly once.
- **Re-validate at approve time** — before placing, re-check the order still passes the risk
  gate and sizing (the market moved since the proposal was written).
- **Paper-only guard stays** while this is a paper feature — refuses the instant it sees a
  live account. (The live version is a deliberate, separate, later step — see §7.)
- **Expiry** — stale proposals auto-cancel so nothing fires late.

## 6. ⚠️ Keep it OFF Accounts A and B (honesty boundary)

A and B are the **pure full-auto experiment.** The moment a human approves their trades,
they stop being "the auto agent" — the comparison is contaminated and the track record no
longer measures what it claims to. So:

- **Default recommendation:** run manual-approval on a *separate* paper account, not A or B,
  so both keep running auto and the honest A-vs-B record keeps accumulating.
- **User's decision (2026-11-07): use Account B.** This is allowed, with eyes open: once B is
  human-gated it is no longer a pure auto account, so from that point B's record measures
  "agent + human" and the A-vs-B comparison changes meaning. A stays pure either way. If
  preserving B's clean auto record later matters, switch to the fresh-sandbox fallback above.

## 7. The live bridge (later, your hands only)

Once you trust it on paper, the *same* mode can point at a **live** account C: the agent
proposes a **real** trade, you review, you approve. What changes vs. paper is only:

- live keys + live URL (**you** add them, never me, never committed),
- the paper guard flipped for C (**you** flip it, knowingly).

Even then: the agent **cannot place a trade by itself** — your click is always the trigger.
And per the hard rule, **I don't flip it to live or place real orders** — that step is yours.

## Paper vs live
| | Paper (build first) | Live C (later) |
|---|---|---|
| Agent proposes | ✅ | ✅ |
| You approve each | ✅ | ✅ |
| The order placed on approve | 📄 paper | 💸 **real** |
| Who activates live | — | **you, by hand** |

## Not done on purpose
- No auto-approve, no "approve all" shortcut — that would just be full-auto with extra steps.
- Not bolted onto A or B (see §6).
- No live keys anywhere in the paper build.

## Decisions (recorded 2026-11-07 — still SPEC; nothing built)
1. **Account: B.** User chose Account B (A is the pure V1 options-only research account and
   stays untouched). ⚠️ Honest note: turning approval mode ON for B changes B from "pure
   full-auto" to "human-gated," so B's track record stops being a clean auto-agent record and
   the A-vs-B comparison shifts meaning. User accepted this (B is the experimental account).
   Re-confirm at build time; fallback (a fresh paper sandbox, leaving B's auto record intact)
   stays on the table.
2. **Expiry: 15 min** — a pending proposal auto-cancels after 15 minutes.
3. **Approve from: Discord AND dashboard** — both surfaces.
4. **Notifications: Discord ping on new proposal, and approve from Discord directly** (not
   just notified). ⚠️ Build note: this needs a Discord **interaction/button handler** (a bot
   that receives clicks), not just the existing one-way journal webhook — more than a ping.
