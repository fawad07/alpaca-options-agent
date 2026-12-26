"""
destinations.py — the dual bank + wallet destination ledger (Account C plan, Decision 3).

Turns an APPROVED harvest dollar amount (validated by harvest.py's gate) into recorded
legs — a bank leg and/or a wallet leg — split by dollar amount, with a configurable default
split. It MOVES NO MONEY: it records where the owner will route the withdrawal; the owner
executes each leg by hand in Alpaca's own UI (on paper B the whole thing is ledger-only).

Honesty / safety rails baked in:
  • Destinations are referenced by NICKNAME only. The bot stores a label + type (+ coin for a
    wallet) — NEVER a bank number or wallet address. Real addresses live in Alpaca's whitelist.
  • A wallet destination may only be BTC/ETH (Alpaca's withdrawable set). SOL/LTC CANNOT be
    registered as a wallet destination (they're not ERC-20) — so the "route to the bank rail"
    rule is enforced structurally, at registration.
  • Per-leg TAX treatment is recorded: a bank leg is funded from settled cash (no NEW taxable
    event — the gains were realized at the trade exit, already in the disposal ledger); a wallet
    leg transfers a coin you already hold to your own wallet (not a sale → generally deferred).
    Estimates / general info, NOT tax advice.
  • A wallet leg warns if you don't actually hold enough of that coin, and a rail-minimum / fee
    note fires on a too-small leg.

Money-out accounting reuses capital.record_withdrawal (bumps `withdrawn` so working_equity
excludes it, exactly like the cash-out tool); the per-leg detail goes to harvests-<acct>.csv.

Design: docs/DESIGN_harvest.md  (Decision 3)
"""
from __future__ import annotations
import os, csv, json, datetime as dt
from zoneinfo import ZoneInfo
import config as C

_DIR = os.path.dirname(__file__)
_ET = ZoneInfo('America/New_York')
_EPS = 0.01
BANK, WALLET = 'bank', 'wallet'


def _safe(name: str) -> str:
    return name.replace('/', '-')


def _ts() -> str:
    return dt.datetime.now(_ET).strftime('%Y-%m-%d %H:%M ET')


# ═══════════════════════════════════════════════════════════════════════════════
# Destinations registry  (nickname → {kind, coin}; NO address ever stored)
# ═══════════════════════════════════════════════════════════════════════════════
def registry_path(name: str) -> str:
    return os.path.join(_DIR, f'destinations-{_safe(name)}.json')


def destinations(name: str) -> list:
    try:
        with open(registry_path(name)) as f:
            d = json.load(f)
            return d if isinstance(d, list) else []
    except Exception:
        return []


def get_destination(name: str, nickname: str) -> dict | None:
    return next((d for d in destinations(name) if d['nickname'] == nickname), None)


def register(name: str, nickname: str, kind: str, coin: str | None = None,
             note: str = '') -> dict:
    """Register a destination by NICKNAME only. kind='bank' or 'wallet'. A wallet needs a coin,
    which MUST be in HARVEST_WALLET_COINS (BTC/ETH) — SOL/LTC are refused (not withdrawable to a
    wallet). No address is stored; the real address lives in Alpaca's whitelist."""
    nickname = str(nickname).strip()
    if not nickname:
        raise ValueError('nickname is required')
    if kind not in (BANK, WALLET):
        raise ValueError("kind must be 'bank' or 'wallet'")
    coin = (coin or '').strip().upper() or None
    if kind == WALLET:
        if not coin:
            raise ValueError('a wallet destination needs a coin (e.g. BTC or ETH)')
        if coin not in C.HARVEST_WALLET_COINS:
            raise ValueError(
                f"{coin} is not withdrawable to a wallet (not ERC-20 on Alpaca). "
                f"Withdrawable: {', '.join(C.HARVEST_WALLET_COINS)}. Use the bank rail for {coin}.")
    else:
        coin = None
    if get_destination(name, nickname):
        raise ValueError(f"a destination named '{nickname}' already exists")
    items = destinations(name)
    entry = {'nickname': nickname, 'kind': kind, 'coin': coin, 'note': note,
             'added': _ts()}
    items.append(entry)
    with open(registry_path(name), 'w') as f:
        json.dump(items, f, indent=2)
        f.write('\n')
    return entry


def remove_destination(name: str, nickname: str) -> bool:
    items = destinations(name)
    kept = [d for d in items if d['nickname'] != nickname]
    if len(kept) == len(items):
        return False
    with open(registry_path(name), 'w') as f:
        json.dump(kept, f, indent=2)
        f.write('\n')
    return True


# ═══════════════════════════════════════════════════════════════════════════════
# Planning  (pure — validate a split against the gate + rules; move nothing)
# ═══════════════════════════════════════════════════════════════════════════════
def default_split(total: float, dests: list, bank_frac: float | None = None) -> list:
    """Build default legs for `total`. If both a bank and a wallet destination exist, divide
    bank_frac to the first bank dest and the rest to the first wallet dest; if only one kind
    exists, send it all there. Returns [{'dest','amount'}]; empty if no destinations."""
    bank_frac = C.HARVEST_DEFAULT_BANK_FRAC if bank_frac is None else float(bank_frac)
    total = round(float(total), 2)
    bank = next((d for d in dests if d['kind'] == BANK), None)
    wallet = next((d for d in dests if d['kind'] == WALLET), None)
    if bank and wallet:
        b = round(total * bank_frac, 2)
        return [{'dest': bank['nickname'], 'amount': b},
                {'dest': wallet['nickname'], 'amount': round(total - b, 2)}]
    if bank:
        return [{'dest': bank['nickname'], 'amount': total}]
    if wallet:
        return [{'dest': wallet['nickname'], 'amount': total}]
    return []


def plan(total: float, legs: list, *, max_safe: float, dests: list,
         held_value: dict | None = None, min_useful: float | None = None,
         wallet_fee_pct: float | None = None) -> dict:
    """Validate a routing plan. `legs`: [{'dest': nickname, 'amount': $}]. `max_safe`: the
    gate's max_safe_harvest. `held_value`: {COIN: usd_value_held} for the wallet held-coin check.
    Returns {ok, total, legs:[enriched], errors, notes}. Moves nothing."""
    held_value = held_value or {}
    min_useful = C.HARVEST_MIN_USEFUL if min_useful is None else float(min_useful)
    wallet_fee_pct = C.HARVEST_WALLET_FEE_PCT if wallet_fee_pct is None else float(wallet_fee_pct)
    total = round(float(total), 2)
    errors, notes, enriched = [], [], []

    if total <= 0:
        errors.append('Enter a harvest total greater than $0.')
    if total > float(max_safe) + _EPS:
        errors.append(f"${total:,.2f} exceeds the gate's max safe harvest ${float(max_safe):,.2f}.")

    legsum = round(sum(float(l.get('amount', 0) or 0) for l in legs), 2)
    if legs and abs(legsum - total) > _EPS:
        errors.append(f"legs sum to ${legsum:,.2f}, which must equal the total ${total:,.2f}.")
    if not legs:
        errors.append('No legs — register a destination and specify a split.')

    for l in legs:
        d = next((x for x in dests if x['nickname'] == l.get('dest')), None)
        amt = round(float(l.get('amount', 0) or 0), 2)
        row = {'dest': l.get('dest'), 'amount': amt, 'kind': None, 'coin': None,
               'tax_treatment': '', 'ok': True}
        if not d:
            row['ok'] = False
            errors.append(f"unknown destination '{l.get('dest')}' (register it first).")
            enriched.append(row); continue
        row['kind'], row['coin'] = d['kind'], d.get('coin')
        if amt <= 0:
            row['ok'] = False
            errors.append(f"leg '{d['nickname']}' amount must be > 0.")
        if d['kind'] == BANK:
            row['tax_treatment'] = ('from settled cash — no NEW taxable event '
                                    '(gains were realized at the trade exit). Estimate, not advice.')
        else:  # WALLET
            row['tax_treatment'] = (f"transfer of held {d['coin']} to your own wallet — not a sale, "
                                    f"generally deferred until you later sell it. Estimate, not advice.")
            have = float(held_value.get(d['coin'], 0) or 0)
            if amt > have + _EPS:
                notes.append(f"⚠️ wallet leg '{d['nickname']}' wants ${amt:,.2f} of {d['coin']} but you "
                             f"hold only ${have:,.2f} — the rest would require BUYING {d['coin']} first; "
                             f"consider routing it to the bank rail instead.")
            fee = amt * wallet_fee_pct
            notes.append(f"ℹ️ wallet leg '{d['nickname']}': ~${fee:,.2f} network/withdraw fee (~"
                         f"{wallet_fee_pct:.2%}); verify the address in Alpaca — transfers are irreversible.")
        if 0 < amt < min_useful:
            notes.append(f"ℹ️ leg '{d['nickname']}' ${amt:,.2f} is below a typical withdrawal "
                         f"minimum (~${min_useful:,.0f}) — the rail may reject it. Confirm in-app.")
        enriched.append(row)

    ok = not errors and all(r['ok'] for r in enriched)
    return {'ok': ok, 'total': total, 'max_safe': round(float(max_safe), 2),
            'legs': enriched, 'errors': errors, 'notes': notes}


# ═══════════════════════════════════════════════════════════════════════════════
# Recording  (write the leg detail + bump `withdrawn`; still moves no real money)
# ═══════════════════════════════════════════════════════════════════════════════
HARVEST_FIELDS = ['timestamp_et', 'account', 'harvest_id', 'leg', 'kind', 'dest_nickname',
                  'coin', 'amount', 'tax_treatment', 'note']


def harvests_path(name: str) -> str:
    return os.path.join(_DIR, f'harvests-{_safe(name)}.csv')


def harvests(name: str) -> list:
    p = harvests_path(name)
    if not os.path.exists(p):
        return []
    try:
        return list(csv.DictReader(open(p)))
    except Exception:
        return []


def record(name: str, plan_result: dict, *, equity_before: float,
           bump_withdrawn: bool = True, note: str = '') -> dict:
    """Record an APPROVED, VALID plan: append one harvests-<acct>.csv row per leg, and (by
    default) bump `withdrawn` via capital.record_withdrawal for the total so working_equity
    excludes it — same accounting as the cash-out tool. On paper B this simulates the outflow;
    no real transfer happens. Refuses to record an invalid plan."""
    if not plan_result.get('ok'):
        raise ValueError('refusing to record an invalid plan: ' + '; '.join(plan_result.get('errors', [])))
    total = round(float(plan_result['total']), 2)
    hid = dt.datetime.now(_ET).strftime('%Y%m%d%H%M%S')
    ts = _ts()
    path = harvests_path(name)
    is_new = not os.path.exists(path)
    with open(path, 'a', newline='') as f:
        w = csv.DictWriter(f, fieldnames=HARVEST_FIELDS)
        if is_new:
            w.writeheader()
        for i, leg in enumerate(plan_result['legs'], 1):
            w.writerow({'timestamp_et': ts, 'account': name, 'harvest_id': hid, 'leg': i,
                        'kind': leg['kind'], 'dest_nickname': leg['dest'], 'coin': leg.get('coin') or '',
                        'amount': round(float(leg['amount']), 2),
                        'tax_treatment': leg['tax_treatment'], 'note': note})
    if bump_withdrawn:
        import capital
        legdesc = "; ".join(f"{l['kind']} ${float(l['amount']):,.2f}"
                            f"{(' ' + l['coin']) if l.get('coin') else ''}" for l in plan_result['legs'])
        capital.record_withdrawal(name, amount=total, sold=False, realized_gain=0.0,
                                  tax_rate=0.0, est_tax=0.0, after_tax=total,
                                  equity_before=float(equity_before),
                                  note=f'harvest {hid}: {legdesc}' + (f' | {note}' if note else ''))
    return {'harvest_id': hid, 'account': name, 'total': total, 'legs': plan_result['legs']}


# ── live glue (gather gate + held coins, then plan) ─────────────────────────────
def _held_value_by_coin(positions: list) -> dict:
    """{COIN: total USD market value held} from broker crypto positions (e.g. BTCUSD → BTC)."""
    out: dict[str, float] = {}
    for p in positions:
        sym = str(p.get('symbol', '')).replace('/', '').upper()
        base = sym[:-3] if sym.endswith('USD') else sym
        if base:
            out[base] = round(out.get(base, 0.0) + float(p.get('market_value', 0) or 0), 2)
    return out


async def plan_live(acct, total: float, legs: list | None = None, year=None) -> dict:
    """Live: validate a routing plan for `acct` against the current gate + holdings. `legs`
    None → use the default split across the registered destinations. Records nothing."""
    import harvest
    inp = await harvest._inputs(acct, year)
    gate = harvest.evaluate(total, equity=inp['equity'], basis=inp['basis'],
                            free_cash=inp['free_cash'], positions=inp['positions'],
                            tax_owed=inp['tax_owed'])
    dests = destinations(acct.name)
    legs = legs if legs is not None else default_split(total, dests)
    out = plan(total, legs, max_safe=gate['max_safe_harvest'], dests=dests,
               held_value=_held_value_by_coin(inp['positions']))
    out['equity_before'] = inp['equity']
    out['gate'] = gate
    return out


# ── pretty-print ────────────────────────────────────────────────────────────────
def render_plan(p: dict) -> str:
    L = [f"  routing ${p['total']:,.2f}  (gate max safe ${p['max_safe']:,.2f}) — "
         f"{'✅ OK to record' if p['ok'] else '⛔ not valid'}"]
    for leg in p['legs']:
        mark = '✓' if leg['ok'] else '✗'
        tag = f"{leg['kind']}" + (f"/{leg['coin']}" if leg.get('coin') else '')
        L.append(f"     {mark} ${leg['amount']:,.2f} → «{leg['dest']}» ({tag})")
        if leg['tax_treatment']:
            L.append(f"         tax: {leg['tax_treatment']}")
    for e in p['errors']:
        L.append(f"  ⛔ {e}")
    for n in p['notes']:
        L.append(f"  {n}")
    L.append("  (ledger-only — the bot records the plan; YOU execute each leg by hand in Alpaca.)")
    return "\n".join(L)


# ── tiny CLI ────────────────────────────────────────────────────────────────────
#   python destinations.py list B
#   python destinations.py add  B "Chase checking" bank
#   python destinations.py add  B "Ledger cold" wallet BTC
#   python destinations.py plan B 400              (default split; read-only preview)
def main() -> None:
    import sys, asyncio
    from accounts import ACCOUNTS, current_account
    args = sys.argv[1:]
    cmd = args[0] if args else 'list'
    name = args[1] if len(args) > 1 else 'B'
    if cmd == 'add':
        nick, kind = args[2], args[3]
        coin = args[4] if len(args) > 4 else None
        print('registered:', register(name, nick, kind, coin))
    elif cmd == 'remove':
        print('removed' if remove_destination(name, args[2]) else 'not found')
    elif cmd == 'plan':
        total = float(args[2])
        acct = ACCOUNTS.get(name, current_account())
        res = asyncio.run(plan_live(acct, total))
        print(f"\n=== Harvest destination plan · account {name} ===")
        print(render_plan(res))
    else:  # list
        ds = destinations(name)
        print(f"destinations for {name}:" if ds else f"no destinations for {name} yet.")
        for d in ds:
            print(f"  «{d['nickname']}»  {d['kind']}" + (f"/{d['coin']}" if d.get('coin') else ''))


if __name__ == '__main__':
    main()
