# Design: Profit Harvesting & Withdrawal (Account C plan — rehearsed on B)

**Status: 🟢 BUILT on paper B (branch `feat/harvest-rehearsal`) — all 4 decisions LOCKED (3 & 4 on
2026-12-25); NOT flipped to live C.** This is the plan for how the future real-money **Account C** will
pay its owner back, now **rehearsed end-to-end on paper Account B**, building on the existing cash-out
rehearsal tool ([`DESIGN_cashout.md`](DESIGN_cashout.md)) and the [regime switcher](DESIGN_regime.md)
(both on B). Built modules: `ledger.py` (deposits→basis + the FIFO tax ledger), `fills.py`
(rebuilds that ledger from Alpaca's own fill + fee records), `harvest.py` (safety gate, Decision 2), `destinations.py` (dual
bank+wallet ledger, Decision 3), `report.py` (Form 8949 / Schedule D builder, Decision 4), and
`flatten.py` (emergency full-exit → every sell confirmed filled, then booked at its real price). The only
simulated step is the actual money-leaves-the-account transfer (standing rule); deposits are recorded by
hand. Next step is go-live on C, by hand (checklist below).

> **Standing rule (2026-12-25): B mirrors C exactly and treats paper money as real.** Every part of
> this plan is rehearsed on B as if the dollars were real, so C can go live with nothing untested —
> **with the single exception of the actual withdrawal execution**, which stays ledger-only (simulated)
> on B. The decide/log/safety/tax math is fully exercised; only the final "money leaves the account"
> step is mocked until C.

## Guiding principle (same honesty bar as the rest of Risk Gate)
> **The bot does the decide-and-log + safety math. You execute the actual withdrawal by hand.**
> It shows facts and estimates, never a "safe/unsafe" financial verdict in the advice sense and
> never tax advice. On real money it can *advise and withhold its OK*, but it must **never lock or
> seize your own money** — you can always move your funds yourself. The hard trigger stays with you.

Claude (the assistant) will build the decide/log/safety math and the paper rehearsal, but will not
move real money, enter a wallet address, approve a withdrawal, or flip C live — those are the
owner's by-hand actions, exactly like the live-trading switch.

---

## The model — "harvest-accumulator" (Decision 1, locked)

The owner **drips capital in over time** (ongoing small deposits, not one lump), lets the bot grow
it, and harvests **profit** when it's safe. Everything rides on a **contributions ledger** so a
deposit is never mistaken for a gain:

- **basis** = total of everything deposited (your money).
- **harvestable profit** = `equity − basis` (only what the bot actually earned).

Two separate levers:
- **Lever A — profit harvest (routine):** withdrawals take only `equity − basis`; your contributed
  capital is never touched and keeps compounding. This is the normal "the bot says it's OK" path.
- **Lever B — capital return (deliberate):** actually pulling contributed capital back out. A
  conscious de-risk / wind-down move, **not** automatic while still contributing.

**Amount mechanism:** the **owner proposes the amount**; the bot **safety-checks it** and reports
*safe* / *not safe* with a plain-English reason. On **paper B** it can hard-block (it owns the
ledger). On **real C** it only withholds its OK and explains why.

### Why deposits must not look like profit (worked example)
| When | Action | basis (deposits) | equity | profit = equity − basis |
|---|---|---|---|---|
| Jan | deposit $2,000 | $2,000 | $2,000 | $0 |
| Feb | +$1,000 (bot earned ~$200) | $3,000 | $3,200 | **$200** |
| Mar | +$1,000 (grew ~$300) | $4,000 | $4,500 | **$500** |
| Apr | hold, it grows | $4,000 | $5,200 | **$1,200** |

February's equity is $3,200, but profit is only **$200** — the other $1,000 is the deposit. Without
the ledger that deposit would masquerade as a gain and corrupt the track record.

---

## The safety gate (Decision 2, locked)

When the owner proposes a harvest amount, **all** of these must pass; the **most restrictive wins**.
Each check either passes or fails with a reason.

| # | Check | Rule | Status |
|---|---|---|---|
| 1 | **Profit-only** | amount ≤ harvestable profit (`equity − basis`) | ✅ enforce |
| 2 | **Cushion (30%)** | after harvest, `equity ≥ 1.30 × basis` | ✅ enforce |
| 4 | **No force-sell** | harvest only settled cash / a clean exit; never liquidate a position that has a live stop just to fund a withdrawal | ✅ enforce |
| 5 | **Tax reserve** | sweep estimated tax to a **separate account**; never let a harvest leave you unable to cover tax owed (see below) | ✅ enforce |
| 6 | **Working-capital floor** | keep `equity ≥ FLOOR` so the strategy can still place trades | ✅ enforce (small) |
| 3 | **Mid-drawdown** | *(not a gate)* — at most a silent informational note; never a veto, since taking profit before a downturn can be sensible | ❌ not gated |

### Check 2 — cushion is a **percentage**, not a fixed $
A fixed dollar cushion can't work when deposits grow over time, so it's tied to basis and scales
automatically: keep equity **≥ 1.30 × basis** after any harvest. E.g. basis $4,000 → keep $5,200 in;
add $2,000 → basis $6,000 → cushion auto-rises to $7,800.

### Check 6 — working-capital floor vs. the cushion
They protect **different things**:
- **Cushion** protects *your money* (don't harvest below a safety margin over what you put in). Scales with basis.
- **Floor** protects *the strategy's ability to run* (don't shrink the account below the minimum needed to place trades). An absolute minimum.

Because harvesting is **profit-only + 30% cushion**, equity can never drop below `1.30 × basis` from a
withdrawal — so the floor is mostly redundant **once the account is healthy**. It does independent
work only in the **small-account phase**. Since contributions here **start small (well under $1,000)**,
a small floor is kept as a cheap seatbelt for exactly that early window, then stays silent forever after.
- **FLOOR default = $500** (configurable). Rationale: enough to place a trade or two; low enough not to
  freeze a just-funded small account. Revisit as the account grows.

### Check 5 — tax, made easy and unconfusing
**The taxable event is the bot's SALE, not your withdrawal.** Every profitable position the bot closes
is a **realized short-term gain**, taxed that year **whether or not you withdraw**. So the system keeps
**two separate tallies and never mixes them**:

| Tally | Tracks | Driven by | Purpose |
|---|---|---|---|
| **A — Tax owed (YTD)** | Σ realized gains from closed trades × rate | the bot's **trades** | the real liability |
| **B — Harvestable now** | `equity − basis`, after checks 1/2/4/6 | your **withdrawal** request | what you can safely pull |

Mechanics:
1. A **running "tax owed" number** (Tally A) updates on every closed trade — always visible.
2. On each harvest, the estimated tax slice is **swept to a separate tax account immediately** (the
   owner's reasoning: a tax bill is due fast and shouldn't wait on the bot's harvest timing). On paper
   B this is a dedicated "tax bucket" ledger line; on real C it's the owner's by-hand transfer.
3. The gate **won't let a harvest leave you unable to cover tax owed.**
4. A **year-end tax report** (CSV: date, realized gain, holding period, estimated tax per event) — the
   "taxes done easily" deliverable; file from one clean sheet.
5. **Combined rate default = 30%** = **24% federal** (mid short-term / ordinary-income assumption) **+ 6%
   state** (the generic average — see Decision 4 below), both editable to the owner's exact bracket + state.
   **Estimate only — never tax advice.**

---

## Destination — bank and/or crypto wallet (Decision 3, locked 2026-12-25)

The safety gate is **destination-agnostic**: decisions 1 & 2 produce one number — **max-safe-harvest, in
dollars**. Decision 3 only routes that number. The owner wanted **both rails, splittable**.

### The two rails
| | 🏦 Bank (USD) | 👛 Crypto wallet (coins) |
|---|---|---|
| What moves | Dollars | The actual coin |
| Steps | sell → USD cash → ACH/wire to linked bank | transfer held coin → whitelisted external address |
| You keep | Cash | Crypto exposure, in self-custody |
| Speed | ACH ~1–3 biz days (wire same-day, fee) | minutes–hour once it clears the network |
| Tax (general, not advice) | selling to USD **realizes the gain now** | moving your own coin to your own wallet = **not a sale, generally not taxable** until a later sale |
| Main risk | slow | wrong address = gone forever |

The bank rail is the **universal fallback** (works for any profit). The wallet rail is the **tax-deferred**
option but only for coins Alpaca can actually send out.

### Mechanics of "both / split"
1. Bot computes **max-safe-harvest = $X** (decisions 1 & 2).
2. Owner gives a **dollar split**, e.g. "$300 → bank, $200 of BTC → wallet", total ≤ $X.
   A configurable **default split** (`$x→bank / $y→wallet`) applies when the owner doesn't specify;
   always overridable per harvest.
3. Bot validates the total against the gate, then **logs two tagged instructions** (a bank leg and a
   wallet leg) and updates the ledger + tax tally **per leg** (bank leg books a realized sale; a
   wallet transfer of an already-held coin does not).
4. Owner **executes both by hand in Alpaca's own UI.** The bot never moves money.

### Destinations are referenced by **nickname only**
The bot stores a **label** ("Chase checking", "Ledger cold"), never a bank number or wallet address.
Real addresses live only in Alpaca's own whitelist. This keeps the single most dangerous value — the
wallet address — entirely out of the bot and out of Claude's hands. Wallet legs also carry an extra
"irreversible, verify the address" note in the advice.

### Verified Alpaca reality (checked 2026-12-25 — confirm in-app at go-live)
Alpaca has a real Crypto Wallets API, but with constraints that shape the rails:
- **Withdrawable coins = BTC, ETH, and ERC-20 tokens only** ("Bitcoin (BTCUSD), Ethereum (ETHUSD) and
  all Ethereum (ERC-20) based tokens for deposits and withdrawals"). **ERC-20 only on the Ethereum
  network** (not Polygon/Tron/Avalanche).
- **⚠️ SOL and LTC are NOT withdrawable to a wallet** — neither is an ERC-20. They are tradable, just
  not coin-transferable. → **SOL/LTC harvests use the bank rail only** (sell→USD→ACH). Nothing is lost
  vs. holding them, since that sale realizes the gain anyway.
- Blue-chip ERC-20s that are **both tradable and wallet-withdrawable**: **LINK, UNI, AAVE** (and
  stablecoins **USDC/USDT**). NOTE: adding any of these to the trading universe is a **strategy**
  decision (signals/backtest must support it), **never** done just to unlock the wallet rail.
- Selling profit into **USDC** to withdraw on the crypto rail is still a **sale = realizes the gain** —
  it's the bank rail in a crypto coat, not a tax-deferral win.
- **Fees:** ~**0.5%** of the amount withdrawn + a per-asset fixed gas fee.
- **Address safety:** whitelist first; KYT-screened; **24-hour hold** on a newly added address; MFA enforced.
- **Region:** crypto is limited to ~**25 US states** (page dated May 2023, likely grown; **New York not
  listed**). This covers *trading* eligibility; withdrawal may differ. **Owner verifies their own state
  in-app at C go-live** — tracked as a checklist item, not finalized here.

### The bot's auto-routing rule (enforced)
When a wallet leg is requested, the bot checks the coin is **BTC/ETH** (the project's withdrawable set)
*and* that enough of that coin is actually held; otherwise it **routes that portion to the bank leg** and
says why. The owner never has to remember which coin can go where.

---

## Tax detail (Decision 4, locked 2026-12-25)

Refines Check 5. **All numbers are estimates — never tax advice; file from a tax pro.** Built on real
IRS rules (sources at bottom). Full **A–F scope** goes into the rehearsal; **G (state) + the report
columns** are config/format, not extra logic.

**The combined reserve default = 30%** = 24% federal + 6% state (see below). Editable.

### The IRS facts this honors
- **Crypto is property; every disposal is taxable** — sell for USD, **swap coin→coin**, or spend. Buy-and-hold
  is not; **moving your own coin to your own wallet is not** (this is why the Decision 3 wallet leg defers tax).
- **Holding period:** held **≤ 1 year → short-term = ordinary income** (10–37%); **> 1 year → long-term** (0/15/20%).
- Report on **Form 8949 → Schedule D**; answer the 1040 digital-asset question.
- **Form 1099-DA:** Alpaca reports proceeds (from 2025) + basis (from 2026) to the IRS. It doesn't settle the
  tax — **your own records are the source of truth** for any basis left blank; the report is built to reconcile against it.
- **Wash-sale rule currently does NOT apply to crypto** (§1091 = securities only; crypto = property). A 2026
  bill could change this for later sales — not enacted. Hence the toggle in E below.

### A–F report scope (all built into the rehearsal)
| | Item | Design |
|---|---|---|
| **A** | **Report format** | Year-end CSV, **one row per disposal**, columns aligned to **Form 8949** (asset, date acquired, date sold, proceeds, cost basis, gain/loss, **holding-period tag**, est. tax) + a **Schedule D-style summary** (short- vs long-term totals). |
| **B** | **Short vs long** | **Computed + tagged per lot**, never assumed. Strategy holds days–weeks → expect ~all short-term, but a long-held lot is flagged so the lower long-term rate can apply. |
| **C** | **Cost-basis method** | **FIFO, per-account** (IRS default absent specific-ID; IRS now requires per-account basis tracking). Bot owns all trades in one account → clean and defensible. |
| **D** | **Losses** | Realized losses **net against** realized gains in the YTD tax-owed tally (report shows net). The $3k ordinary-income offset + loss carryforward are filing-time steps, noted not computed. |
| **E** | **Wash-sale** | **Off by default** (current law: N/A to crypto), as a **config toggle** `WASH_SALE_CRYPTO` so it flips if the 2026 bill passes. Report flags the uncertainty. |
| **F** | **Wallet-transfer carryover** | A coin harvested to your own wallet is marked **"basis carried out — future sale not bot-tracked"**, so there's no gap or double-count when you later sell it from the wallet (outside the bot's view). |

### G — state tax (the generic default, so the owner's state is never needed)
- `STATE_TAX_RATE` **default = 6%** — the average top-marginal ordinary-income rate across the **42 US
  jurisdictions that tax ordinary income** (range 2.50%–13.30%; 9 states tax it at 0%). Computed from the
  Tax Foundation 2026 table.
- **Why an average is safe here:** these are *top-marginal* rates, so for graduated states (CA, NY…) they
  **overstate** a modest filer's real rate → the reserve errs on the **over**-save side, which is the safe
  direction for "don't get caught short." It only under-reserves for a high earner in a high-tax state —
  not the small-account phase; the override covers it if that ever changes.
- Shown as a **separate line** from federal in the report. Owner can replace 6% with their exact state rate
  anytime for precision — the bot still never stores *which* state.
- Quirks the average smooths over (all make a real state line *lower*, i.e. 6% over-reserves): Missouri
  exempts capital gains; Washington taxes only long-term gains (short-term crypto = 0%).

---

## Emergency liquidation ("flatten") + withdrawal-rail limits (design notes, 2026-12-26)

### Flatten — a deliberate full exit, and its tax MUST land in the ledger
A "sell everything → cash" is a **deliberate, owner-commanded full exit**, not a routine harvest, so
it is **allowed** — it is *not* a Check-4 "no force-sell" violation (that check only stops the *routine
harvest gate* from quietly liquidating a stop-protected position; an explicit flatten is the owner's own
call). Three independent ways exist, in order of independence:
1. **Alpaca's own UI/API "close all positions"** — one action, market-sells everything to cash, **needs
   no bot code and cannot be blocked by any gate** → the true independent kill switch (matches the
   standing rule: the bot must never lock the owner's money; they can always exit themselves).
2. An optional **bot `flatten` command** — market-sells every holding via `close_position` (plumbing
   already exists in `cashout.py` / `agent.py`; handles crypto).
3. `cashout execute` at its maximum (sell what's needed → sell everything).

**The hard rule (owner's requirement, 2026-12-26):** a flatten triggers a large **taxable event**, and
Alpaca will **not** compute the tax for you. So **every disposal — normal exit, harvest sell, AND the
emergency flatten — routes through the one "record realized disposal" path** that writes a Form 8949 row
(proceeds from the actual fill, FIFO per-account basis, gain/loss, short/long tag, est. tax at the 30%
combined default) and updates the tax-owed-YTD tally. **Flatten can never bypass tax-logging.** Result:
the instant a flatten completes, the year-end report already holds every line — a clean sheet to hand a
tax pro, nothing reconstructed by hand.
- **Losses net against gains** in the same ledger, so the taxable figure is the *net* (a forced exit in a
  downturn can realize a net loss → lower tax / carryforward).
- **Liability is visible immediately** (the YTD tally updates in the same pass).
- **Reconciles with Alpaca's Form 1099-DA** (proceeds 2025+, basis 2026+) — the bot's ledger is the
  running estimate the 1099-DA doesn't give you. Estimate only; the pro finalizes.

### Withdrawal-rail limits — the binding early constraint is the MINIMUM, not the maximum
No single authoritative public cap (Alpaca's crypto agreement says it "may impose limits … in a single
transfer or over … one day"; real figures show in-account). Indicative: **ACH ~$50k/day** (~1/day,
~5 free/mo), **wire** no stated max (~$25/$50 fee), **crypto wallet** per-coin *minimums* (ETH ~0.01,
USDC ~$51) + **0.5% fee + gas** + **24h new-address hold**.
- Because Account C starts well under $1k, the ~$50k/day max is irrelevant for a long time. The real
  early constraint is the **minimum / fee efficiency** → add a gate check that **warns when a requested
  harvest is below the rail's floor or the fee is a large % of it.** Exact numbers → go-live checklist.

---

## Locked parameters (as of 2026-12-24, +Decisions 3 & 4 on 2026-12-25)
| Parameter | Value | Note |
|---|---|---|
| Harvest model | profit-only (Lever A); capital return (Lever B) is a separate deliberate move | Decision 1 |
| Amount | owner proposes; bot safety-gates (hard-block on B; withhold-OK on C) | Decision 1 |
| Cushion | **30% of basis** (min), percentage so it scales with deposits | Decision 2 |
| No force-sell | enforced | Decision 2 |
| Tax reserve | swept to a **separate account**; default rate **24%** | Decision 2 |
| Working-capital floor | **small, default $500** (configurable) | Decision 2 |
| Mid-drawdown | not a gate (info note only) | Decision 2 |
| Destination | **both** bank + wallet, splittable by $; configurable default split | Decision 3 |
| Wallet-eligible coins | **BTC/ETH/PAXG/LINK** (all of B's coins) | Decision 3 |
| Destination identity | **nickname only**; real addresses live in Alpaca's whitelist | Decision 3 |
| Wallet-transfer tax default | transfer to own wallet = **not a realization** (defer); only bank-leg sale taxable — **estimate, confirm w/ tax pro** | Decision 3 |
| Tax reserve (combined) | **30%** = 24% federal + **6% state** (avg of 42 taxing jurisdictions); both editable | Decision 4 |
| Report | Form 8949-aligned CSV per disposal + Schedule D summary; fed/state as separate lines | Decision 4 |
| Cost-basis method | **FIFO, per-account** | Decision 4 |
| Holding period | computed + tagged per lot (short ≤1yr = ordinary; long >1yr = 0/15/20) | Decision 4 |
| Losses | net against gains in the YTD tally | Decision 4 |
| Wash-sale | **off** (N/A to crypto today); `WASH_SALE_CRYPTO` toggle for future law | Decision 4 |
| Wallet-transfer basis | carried out, marked "future sale not bot-tracked" | Decision 4 |

## Open decisions
- **None — design phase complete.** All four decisions locked. Next: build the paper-B rehearsal.

## Go-live checklist (owner, by hand — not finalizable in design)
- [ ] Confirm the owner's **US state** is on Alpaca's current crypto list (in-app, Crypto Transfers).
- [ ] Confirm current **withdrawable-coin list** still = BTC/ETH/ERC-20 (Alpaca wallet FAQ).
- [ ] **Whitelist** each destination address (24-hour hold) + enable **MFA**.
- [ ] Verify current **withdrawal fees** (~0.5% + gas as of 2026-12-25).
- [ ] Confirm current **withdrawal limits** in-account — ACH daily cap (~$50k historically) and each coin's
      **minimum** (the binding early constraint, e.g. ETH ~0.01 / USDC ~$51).

## Implementation — built on paper B (branch `feat/harvest-rehearsal`)
Each design bullet maps to the module that now implements it. Builds on
[`cashout.py`](../cashout.py) / [`capital.py`](../capital.py) (`working_equity` already excludes
withdrawn money so it's never re-traded) and the `withdrawals-B.csv` ledger.
- ✅ **Deposits ledger → `basis`, and the ONE FIFO tax ledger** → [`ledger.py`](../ledger.py).
  Basis is kept independent of `capital.contributed` so the rehearsal mirrors C's drip deposits without
  corrupting B's live cash-out accounting. 
- ✅ **Broker-sourced rebuild** (2026-12-28) → [`fills.py`](../fills.py). `harvest`, `flatten` and `report`
  download every fill and crypto fee from Alpaca and rebuild `lots-*` / `disposals-*` from scratch. This
  replaced the per-run "compare the book and guess the price" step in `agent.py`, which could book a wrong
  price and lost its files between cloud runs. The agent no longer touches the ledger: Alpaca keeps the
  history, so stops that fill between runs and UI "close all" exits are included automatically. The result
  is checked against current holdings, and any gap is reported rather than booked as a sale.
- ⚠️ **Known limits:** crypto only (option/stock fills are counted and reported as left out). Fees in one
  batch are split across its fills by size: exact in total, approximate per line. A **wallet transfer** of
  coins is flagged but not yet removed from the lots; that must be built before C's wallet rail is used.
  Alpaca's history is the source, so keep a copy of each year's report.
- 🔄 **PAXG replaced SOL on B (2026-12-28).** PAXG (Pax Gold) is an ERC-20 token, so it can go to a wallet
  under Alpaca's "all ERC-20" rule; SOL cannot. Chosen for the payout rail, **not** for a proven edge.
  Before C: confirm PAXG's minimum and network fee in-app (Alpaca's public table doesn't list it), and ask
  a tax pro about gold held over a year: it may be taxed as a collectible (up to 28% federal), while the
  ledger assumes 15%. Sales within a year are unaffected.
- 🔄 **LINK replaced LTC on B (2026-12-28)**, for the same reason: LINK is ERC-20 and LTC is not. No edge
  is claimed (5-year backtest with the live rules: LINK −71%, LTC −78%). All four of B's coins can now go
  to a wallet.
- ✅ **Safety gate** (Decision 2) → [`harvest.py`](../harvest.py): profit-only / cushion / no-force-sell /
  tax-reserve / floor checks + `max_safe_harvest`; plus the **rail-minimum / fee advisory** (warn when an
  amount is below the rail floor or the fee is a large % — the early-stage binding constraint, not the max).
- ✅ **Destination ledger** (Decision 3) → [`destinations.py`](../destinations.py): per harvest a **bank leg**
  and/or **wallet leg**, each by **nickname** (no real address stored), coin (wallet legs: BTC/ETH only), $
  amount, and per-leg tax treatment; refuses a non-withdrawable coin to a wallet. On **paper B ledger-only —
  the actual transfer is simulated, never executed** (standing rule).
- ✅ **Tax report builder** (Decision 4) → [`report.py`](../report.py): per-disposal Form 8949 rows (Part I
  short / Part II long), FIFO per-account basis, holding-period tag, fed+state est-tax columns, Schedule D
  summary, unknown-basis warning; designed to reconcile against Alpaca's Form 1099-DA.
- ✅ **`flatten` command** → [`flatten.py`](../flatten.py): deliberate sell-all → cash. It checks
  that the live connection is a paper account, confirms each fill, and never books a refused or unfilled
  sale; the ledger is then rebuilt from Alpaca's records (lines tagged `kind='flatten'`). The Alpaca-UI "close all positions" is documented as the real
  bot-independent kill switch, with `flatten.py reconcile` to refresh the ledger afterwards. Flatten first sets a
  "stay in cash" flag (a watchlist named `RISK-GATE-PAUSED` on the Alpaca account, so the cloud run sees it too).
  The agent buys nothing until `flatten.py resume`.
- Config knobs (all in [`config.py`](../config.py)): `HARVEST_CUSHION_PCT=0.30`, `HARVEST_FLOOR=500`,
  `CASHOUT_TAX_RATE=0.24` (federal), `STATE_TAX_RATE=0.06` (→ 30% combined), `HARVEST_DEFAULT_BANK_FRAC`,
  `HARVEST_WALLET_COINS=BTC,ETH,PAXG,LINK`, `HARVEST_MIN_USEFUL`, `HARVEST_WALLET_FEE_PCT` (wash-sale is off for crypto).
- ⏳ **Still future (not requested yet):** dashboard surfaces (basis · equity · harvestable · tax owed ·
  **max-safe-harvest** · default split); deposits are recorded by hand (by design).
- Rehearsed entirely on **paper B** first (regime trading → profit builds → bot flags a safe harvest →
  practice withdrawal → ledger + tax bucket → year-end report), until C is funded and flipped by hand.

## Related
- [`DESIGN_cashout.md`](DESIGN_cashout.md) — the existing withdrawal-rehearsal foundation (built on B).
- [`DESIGN_regime.md`](DESIGN_regime.md) — the strategy-selection half (the trading that generates the profit).
