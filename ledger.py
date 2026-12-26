"""
ledger.py — harvest-accumulator bookkeeping (paper rehearsal on Account B for the
future real-money Account C). Two honest, ledger-only primitives — they MOVE NO MONEY:

  1. DEPOSITS LEDGER   basis = everything you've put in, so a deposit is never mistaken
                       for profit.  harvestable_profit = equity − basis.
  2. DISPOSAL LOGGER   the ONE place every sale is recorded — a normal stop/TP exit, a
                       harvest sell, OR an emergency flatten. Each disposal becomes a
                       Form 8949 row (FIFO cost basis, signed gain/loss, short/long term,
                       and an ESTIMATED tax = federal + state). No sell path may bypass it,
                       so after any event — including a flatten — the year-end sheet is
                       already complete to hand a tax pro. Powers the tax-owed-YTD tally.

Design modelling note: the harvest basis is kept INDEPENDENT of capital.py's `contributed`.
Paper B really started at $100k (the competition), but C simulates small drip deposits — so
this basis = the sum of the simulated deposits ledger, which lets the rehearsal mirror C
without corrupting B's live cash-out accounting. On real C, basis maps to actual deposits.

Honesty rails: estimates only — NEVER tax advice. Deterministic. Append-only CSVs.
FIFO, per-account (the IRS default absent specific-ID). Wash-sale is OFF (not applicable to
crypto under current law); a toggle is left for if that law changes.

Design: docs/DESIGN_harvest.md  (Decisions 1, 2, 4 + the flatten note)
"""
from __future__ import annotations
import os, csv, datetime as dt
from zoneinfo import ZoneInfo
import config as C

_DIR = os.path.dirname(__file__)
_ET = ZoneInfo('America/New_York')
_LONG_TERM_DAYS = 365   # held MORE than one year → long-term (IRS)


# ── small helpers ──────────────────────────────────────────────────────────────
def _now_et() -> dt.datetime:
    return dt.datetime.now(_ET)


def _ts(when: dt.datetime | None = None) -> str:
    return (when or _now_et()).strftime('%Y-%m-%d %H:%M ET')


def _date(when: dt.datetime | None = None) -> str:
    return (when or _now_et()).strftime('%Y-%m-%d')


def _safe(name: str) -> str:
    return name.replace('/', '-')


def _parse_dt(s: str) -> dt.datetime:
    """Parse a stored timestamp ('YYYY-MM-DD HH:MM ET') or bare date back to a datetime."""
    s = (s or '').replace(' ET', '').strip()
    for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return dt.datetime.strptime(s, fmt).replace(tzinfo=_ET)
        except ValueError:
            continue
    return _now_et()


def _append(path: str, fields: list, row: dict) -> None:
    is_new = not os.path.exists(path)
    with open(path, 'a', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if is_new:
            w.writeheader()
        w.writerow(row)


def _read(path: str) -> list:
    if not os.path.exists(path):
        return []
    try:
        return list(csv.DictReader(open(path)))
    except Exception:
        return []


# ── tax rates (federal + state shown separately — Decision 4) ───────────────────
def tax_rates() -> dict:
    """All ESTIMATE rates, editable via env. Short-term = ordinary (the usual case for
    this strategy); long-term applies only to a lot held > 1 year."""
    fed = float(C.CASHOUT_TAX_RATE_DEFAULT)
    state = float(getattr(C, 'STATE_TAX_RATE', 0.06))
    lt_fed = float(getattr(C, 'LT_TAX_RATE', 0.15))
    return {
        'fed_short': fed, 'state': state, 'short_combined': round(fed + state, 4),
        'fed_long': lt_fed, 'long_combined': round(lt_fed + state, 4),
    }


def _rate_for_term(term: str) -> float:
    r = tax_rates()
    return r['long_combined'] if term == 'long' else r['short_combined']


# ═══════════════════════════════════════════════════════════════════════════════
# 1) DEPOSITS LEDGER  →  basis
# ═══════════════════════════════════════════════════════════════════════════════
DEPOSIT_FIELDS = ['timestamp_et', 'account', 'amount', 'basis_after', 'note']


def deposits_path(name: str) -> str:
    return os.path.join(_DIR, f'deposits-{_safe(name)}.csv')


def deposits(name: str) -> list:
    return _read(deposits_path(name))


def basis(name: str) -> float:
    """Total contributed capital = sum of the deposits ledger. Zero until you record one."""
    return round(sum(float(r.get('amount', 0) or 0) for r in deposits(name)), 2)


def harvestable_profit(name: str, equity: float) -> float:
    """equity − basis, floored at 0 — only what the bot actually earned (never your deposits)."""
    return round(max(0.0, float(equity) - basis(name)), 2)


def record_deposit(name: str, amount: float, note: str = '',
                   when: dt.datetime | None = None) -> dict:
    """Record a (simulated, on paper) drip contribution. Positive amounts only. Appends a
    row and returns it with the new basis. This is the ONLY thing that grows basis."""
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError('deposit amount must be > 0')
    row = {'timestamp_et': _ts(when), 'account': name, 'amount': amount,
           'basis_after': round(basis(name) + amount, 2), 'note': note}
    _append(deposits_path(name), DEPOSIT_FIELDS, row)
    return row


# ═══════════════════════════════════════════════════════════════════════════════
# 2) DISPOSAL LOGGER  (FIFO lots → Form 8949 rows + tax-owed tally)
# ═══════════════════════════════════════════════════════════════════════════════
LOT_FIELDS = ['lot_id', 'buy_ts_et', 'account', 'asset', 'qty', 'cost_per_unit',
              'qty_remaining', 'status', 'note']
# Form 8949-aligned disposal row.
DISPOSAL_FIELDS = ['sell_ts_et', 'account', 'asset', 'qty', 'acquired', 'sold',
                   'proceeds', 'cost_basis', 'gain_loss', 'term',
                   'fed_tax', 'state_tax', 'est_tax', 'kind', 'note']


def lots_path(name: str) -> str:
    return os.path.join(_DIR, f'lots-{_safe(name)}.csv')


def disposals_path(name: str) -> str:
    return os.path.join(_DIR, f'disposals-{_safe(name)}.csv')


def open_lots(name: str, asset: str | None = None) -> list:
    """Open (not fully consumed) lots, oldest first — the FIFO queue."""
    rows = [r for r in _read(lots_path(name)) if r.get('status') == 'open'
            and float(r.get('qty_remaining', 0) or 0) > 1e-12]
    if asset:
        rows = [r for r in rows if r.get('asset') == asset]
    rows.sort(key=lambda r: _parse_dt(r.get('buy_ts_et', '')))
    return rows


def _write_lots(name: str, rows: list) -> None:
    """Rewrite the whole lots file (FIFO consumption edits qty_remaining/status in place)."""
    path = lots_path(name)
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=LOT_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, '') for k in LOT_FIELDS})


def record_buy(name: str, asset: str, qty: float, price: float,
               when: dt.datetime | None = None, note: str = '') -> dict:
    """Open a tax lot. Call this on every acquisition so FIFO basis is known at sale time."""
    qty = float(qty)
    price = float(price)
    if qty <= 0 or price < 0:
        raise ValueError('qty must be > 0 and price >= 0')
    existing = _read(lots_path(name))
    lot_id = f'{_safe(name)}-{len(existing) + 1:05d}'
    lot = {'lot_id': lot_id, 'buy_ts_et': _ts(when), 'account': name, 'asset': asset,
           'qty': round(qty, 10), 'cost_per_unit': round(price, 10),
           'qty_remaining': round(qty, 10), 'status': 'open', 'note': note}
    _append(lots_path(name), LOT_FIELDS, lot)
    return lot


def record_disposal(name: str, asset: str, qty: float, price: float,
                    when: dt.datetime | None = None, kind: str = 'exit',
                    note: str = '') -> dict:
    """The ONE realized-disposal path. FIFO-consume open lots of `asset`, writing a Form
    8949 row per consumed lot (so each row has a single acquired date & holding period).

    `kind` tags why: 'exit' (stop/TP), 'harvest' (profit sell), 'flatten' (emergency full
    exit). A flatten calls this exactly like any other sale — it CANNOT skip tax-logging.

    If open lots don't cover `qty` (e.g. a position acquired before the ledger existed —
    a 'noncovered' asset), the shortfall is recorded with cost_basis = 0 and flagged in the
    note, so a human/tax pro supplies the missing basis rather than it being silently wrong.
    Returns a summary across the row(s). Moves no money.
    """
    qty = float(qty)
    price = float(price)
    if qty <= 0 or price < 0:
        raise ValueError('qty must be > 0 and price >= 0')
    sold_ts = _ts(when)
    sold_date = _date(when)
    sell_dt = when or _now_et()
    rates = tax_rates()

    all_lots = _read(lots_path(name))
    # FIFO queue over this asset's open lots.
    queue = [r for r in all_lots if r.get('asset') == asset and r.get('status') == 'open'
             and float(r.get('qty_remaining', 0) or 0) > 1e-12]
    queue.sort(key=lambda r: _parse_dt(r.get('buy_ts_et', '')))

    remaining = qty
    rows: list[dict] = []
    for lot in queue:
        if remaining <= 1e-12:
            break
        avail = float(lot['qty_remaining'])
        take = min(avail, remaining)
        acquired_dt = _parse_dt(lot['buy_ts_et'])
        term = 'long' if (sell_dt - acquired_dt).days > _LONG_TERM_DAYS else 'short'
        cost = take * float(lot['cost_per_unit'])
        proceeds = take * price
        rows.append(_disposal_row(name, asset, take, acquired_dt, sold_ts, sold_date,
                                  proceeds, cost, term, kind, note))
        lot['qty_remaining'] = round(avail - take, 10)
        lot['status'] = 'open' if lot['qty_remaining'] > 1e-12 else 'closed'
        remaining -= take

    if remaining > 1e-12:
        # Basis unknown (pre-ledger / noncovered). Record honestly with 0 basis + a flag.
        proceeds = remaining * price
        flag = (note + ' | ' if note else '') + 'BASIS UNKNOWN (pre-ledger lot) — supply cost basis'
        rows.append(_disposal_row(name, asset, remaining, None, sold_ts, sold_date,
                                  proceeds, 0.0, 'short', kind, flag))
        remaining = 0.0

    _write_lots(name, all_lots)             # persist FIFO consumption
    for r in rows:
        _append(disposals_path(name), DISPOSAL_FIELDS, r)

    g = round(sum(r['gain_loss'] for r in rows), 2)
    t = round(sum(r['est_tax'] for r in rows), 2)
    return {'account': name, 'asset': asset, 'qty': round(qty, 10), 'kind': kind,
            'proceeds': round(sum(r['proceeds'] for r in rows), 2),
            'cost_basis': round(sum(r['cost_basis'] for r in rows), 2),
            'gain_loss': g, 'est_tax': t, 'rows': rows}


def _disposal_row(name, asset, qty, acquired_dt, sold_ts, sold_date, proceeds, cost,
                  term, kind, note) -> dict:
    gain = proceeds - cost
    rate = _rate_for_term(term)
    rates = tax_rates()
    # Per-row est tax is signed: a loss yields a negative "tax" = the offset value it carries.
    # The netted, non-negative liability is computed at the tally level (tax_summary).
    fed_rate = rates['fed_long'] if term == 'long' else rates['fed_short']
    fed_tax = gain * fed_rate
    state_tax = gain * rates['state']
    return {
        'sell_ts_et': sold_ts, 'account': name, 'asset': asset, 'qty': round(qty, 10),
        'acquired': acquired_dt.strftime('%Y-%m-%d') if acquired_dt else 'UNKNOWN',
        'sold': sold_date, 'proceeds': round(proceeds, 2), 'cost_basis': round(cost, 2),
        'gain_loss': round(gain, 2), 'term': term,
        'fed_tax': round(fed_tax, 2), 'state_tax': round(state_tax, 2),
        'est_tax': round(gain * rate, 2), 'kind': kind, 'note': note,
    }


# ── the running tally + year-end numbers ────────────────────────────────────────
def disposals(name: str, year: int | None = None) -> list:
    rows = _read(disposals_path(name))
    if year is not None:
        rows = [r for r in rows if (r.get('sold', '') or '')[:4] == str(year)]
    return rows


def tax_summary(name: str, year: int | None = None) -> dict:
    """Netted ESTIMATE of tax owed YTD. Short- and long-term gains/losses net WITHIN their
    term (the usual case here is all short-term); only a net POSITIVE gain is taxed. This is
    a planning estimate — the real return nets across terms per IRS ordering; confirm w/ a pro."""
    year = year or _now_et().year
    rows = disposals(name, year)
    net_short = sum(float(r['gain_loss']) for r in rows if r.get('term') == 'short')
    net_long = sum(float(r['gain_loss']) for r in rows if r.get('term') == 'long')
    r = tax_rates()
    owed = max(0.0, net_short) * r['short_combined'] + max(0.0, net_long) * r['long_combined']
    return {
        'account': name, 'year': year, 'disposals': len(rows),
        'net_short_gain': round(net_short, 2), 'net_long_gain': round(net_long, 2),
        'net_gain': round(net_short + net_long, 2),
        'rates': r, 'est_tax_owed': round(owed, 2),
        'note': 'ESTIMATE only — not tax advice. Reconcile against Alpaca Form 1099-DA.',
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 3) RECONCILE  — mirror the broker's book into the lot/disposal ledger each run
# ═══════════════════════════════════════════════════════════════════════════════
def reconcile(name: str, holdings: list, price_lookup: dict | None = None,
              kind: str = 'exit') -> dict:
    """Diff the broker's CURRENT crypto holdings against booked open lots, and record the
    difference — so buys AND sells land in the tax trail without intercepting every order:

      • held more than booked  → a BUY happened  → record_buy(delta @ avg entry price)
      • booked more than held   → a SELL happened → record_disposal(delta) — this catches a
        broker stop_limit that filled BETWEEN runs (the position simply vanished), so no sale
        can slip past tax-logging.

    The agent holds one position per symbol (no pyramiding), so a held position's
    `avg_entry_price` is an exact lot cost. Idempotent per run; ledger-only (moves no money).

    `holdings`     : [{'asset','qty','entry'}] currently held — asset already _norm-alised.
    `price_lookup` : {asset: price} — the exit price for a vanished lot (an estimate; agent
                     passes the last close). Falls back to the held entry, else flags unknown.
    Returns {'buys': [(asset, qty)], 'sells': [(asset, qty, gain_loss)]}.
    """
    price_lookup = price_lookup or {}
    eps = 1e-6          # crypto qty precision is 6 decimals → ignore float dust below this
    held: dict[str, dict] = {}
    for h in holdings:
        a = h['asset']
        held[a] = {'qty': float(h.get('qty') or 0), 'entry': float(h.get('entry') or 0)}

    booked: dict[str, float] = {}
    for lot in open_lots(name):
        booked[lot['asset']] = booked.get(lot['asset'], 0.0) + float(lot.get('qty_remaining') or 0)

    out = {'buys': [], 'sells': []}

    # BUYS — the book shows more than the ledger has (a new/added position)
    for a, h in held.items():
        delta = h['qty'] - booked.get(a, 0.0)
        if delta > eps and h['entry'] > 0:
            record_buy(name, a, delta, h['entry'], note='reconciled from broker book')
            out['buys'].append((a, round(delta, 10)))

    # SELLS — the ledger has more than the book (a closed/reduced position, incl. a stop fill)
    for a, qlot in booked.items():
        delta = qlot - held.get(a, {}).get('qty', 0.0)
        if delta > eps:
            px = price_lookup.get(a) or held.get(a, {}).get('entry') or 0.0
            note = 'reconciled (exit detected from book)'
            if px <= 0:
                note = 'EXIT PRICE UNKNOWN — supply fill price | ' + note
            r = record_disposal(name, a, delta, px, kind=kind, note=note)
            out['sells'].append((a, round(delta, 10), r['gain_loss']))

    return out
