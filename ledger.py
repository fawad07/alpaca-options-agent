"""
ledger.py — harvest-accumulator bookkeeping (paper rehearsal on Account B for the
future real-money Account C). Two honest, ledger-only primitives — they MOVE NO MONEY:

  1. DEPOSITS LEDGER   basis = everything you've put in, so a deposit is never mistaken
                       for profit.  harvestable_profit = equity − basis.
  2. DISPOSAL LEDGER   every sale as a Form 8949 row (FIFO cost basis, signed gain/loss,
                       short/long term, ESTIMATED tax = federal + state). There is ONE way in:
                       rebuild(), fed by fills.py with Alpaca's own fill + fee records. A normal
                       exit, a stop, a harvest sell and an emergency flatten are all just fills,
                       so none can be missed. Powers the tax-owed-YTD tally.

Design modelling note: the harvest basis is kept INDEPENDENT of capital.py's `contributed`.
Paper B really started at $100k (the competition), but C simulates small drip deposits — so
this basis = the sum of the simulated deposits ledger, which lets the rehearsal mirror C
without corrupting B's live cash-out accounting. On real C, basis maps to actual deposits.

Honesty rails: estimates only — NEVER tax advice. Deterministic. deposits-*.csv is append-only and
hand-entered (back it up); lots-*.csv and disposals-*.csv are rebuilt, so never edit them by hand.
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
_QTY_EPS = 1e-9         # coin amounts below this are float noise (Alpaca uses 9 decimals)


# ── small helpers ──────────────────────────────────────────────────────────────
def _now_et() -> dt.datetime:
    return dt.datetime.now(_ET)


def _ts(when: dt.datetime | None = None) -> str:
    return (when or _now_et()).strftime('%Y-%m-%d %H:%M ET')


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
    with open(path, newline='') as f:      # unreadable → raise; never pass for "no records"
        return list(csv.DictReader(f))


def _write(path: str, fields: list, rows: list) -> None:
    """Replace a whole file in one step, so a crash can't leave a half-written ledger."""
    tmp = path + '.tmp'
    with open(tmp, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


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


# ── tax payments, entered by hand ───────────────────────────────────────────────
def tax_paid_path(name: str) -> str:
    return os.path.join(_DIR, f'taxpaid-{_safe(name)}.csv')


def tax_paid(name: str, year: int) -> float:
    return round(sum(float(r['amount']) for r in _read(tax_paid_path(name)) if r['tax_year'] == str(year)), 2)


def record_tax_paid(name: str, tax_year: int, amount: float, note: str = '') -> dict:
    """Write down tax you paid FOR `tax_year` on this account's gains, so its reserve can shrink."""
    tax_year, amount = int(tax_year), round(float(amount), 2)
    if not amount > 0 or amount == float('inf'):
        raise ValueError('the amount paid must be more than $0')
    if not 2000 <= tax_year <= _now_et().year:
        raise ValueError(f'{tax_year} is not a tax year that has started')
    row = {'timestamp_et': _ts(), 'account': name, 'tax_year': tax_year, 'amount': amount, 'note': note}
    _append(tax_paid_path(name), list(row), row)
    return row


def unpaid_tax(name: str, year: int | None = None) -> float:
    """ESTIMATED tax not yet recorded as paid, for every year up to `year` (default: this year). Each year
    stands alone: paying too much for one doesn't cover another."""
    year = year or _now_et().year
    years = {int(r['sold'][:4]) for r in disposals(name)}
    return round(sum(max(0.0, tax_summary(name, y)['est_tax_owed'] - tax_paid(name, y)) for y in years if y <= year), 2)


# ═══════════════════════════════════════════════════════════════════════════════
# 2) DISPOSAL LEDGER  (FIFO lots → Form 8949 rows + tax-owed tally)
# ═══════════════════════════════════════════════════════════════════════════════
LOT_FIELDS = ['lot_id', 'buy_ts_et', 'account', 'asset', 'qty', 'cost_per_unit',
              'qty_remaining', 'status', 'note']
# Form 8949-aligned disposal row.
DISPOSAL_FIELDS = ['sell_ts_et', 'account', 'asset', 'qty', 'acquired', 'sold',
                   'proceeds', 'cost_basis', 'gain_loss', 'term',
                   'fed_tax', 'state_tax', 'est_tax', 'kind', 'order_id', 'note']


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


def order_kinds_path(name: str) -> str:
    return os.path.join(_DIR, f'order-kinds-{_safe(name)}.csv')


def tag_order(name: str, order_id: str, kind: str) -> None:
    """Remember WHY an order was placed ('flatten', 'cashout') — a label for the report only."""
    try:
        _append(order_kinds_path(name), ['order_id', 'kind'], {'order_id': order_id, 'kind': kind})
    except OSError as e:                     # losing a label must never interrupt a sale
        print(f'  (could not label order {order_id}: {e})')


def _term(acquired: dt.date, sold: dt.date) -> str:
    """Long-term = sold AFTER the one-year anniversary of the purchase date."""
    try:
        anniversary = acquired.replace(year=acquired.year + 1)
    except ValueError:                                   # bought on Feb 29
        anniversary = dt.date(acquired.year + 1, 2, 28)
    return 'long' if sold > anniversary else 'short'


def _consume(lots: list, asset: str, qty: float, proceeds: float, when: dt.datetime) -> list:
    """FIFO: take `qty` from the oldest open lots (edited in place). Returns one piece per lot.
    Coins no lot covers (e.g. moved in from elsewhere) come back with acquired=None, cost 0."""
    pieces, left = [], qty
    for lot in lots:                                     # already oldest-first
        if left <= _QTY_EPS:
            break
        have = float(lot['qty_remaining'])
        if lot['asset'] != asset or have <= _QTY_EPS:
            continue
        take = min(have, left)
        acquired = _parse_dt(lot['buy_ts_et']).date()
        pieces.append({'qty': take, 'acquired': acquired, 'cost': take * float(lot['cost_per_unit']),
                       'proceeds': proceeds * take / qty, 'term': _term(acquired, when.date())})
        lot['qty_remaining'] = have - take
        lot['status'] = 'open' if lot['qty_remaining'] > _QTY_EPS else 'closed'
        left -= take
    if left > _QTY_EPS:
        pieces.append({'qty': left, 'acquired': None, 'cost': 0.0,
                       'proceeds': proceeds * left / qty, 'term': 'short'})
    return pieces


def rebuild(name: str, events: list) -> None:
    """Rebuild the lots and disposals files from the complete trade history. The ONLY writer of
    both. `events` (from fills.py): {'ts','side','asset','qty','amount','order_id'}, net of fees.
    Same history in → same files out, so running it twice can't double-count."""
    kinds = {r['order_id']: r['kind'] for r in _read(order_kinds_path(name))}
    lots, merged = [], {}
    for ev in sorted(events, key=lambda e: e['ts']):
        if ev['side'] == 'buy':
            lots.append({'lot_id': f'{_safe(name)}-{len(lots) + 1:05d}', 'buy_ts_et': _ts(ev['ts']),
                         'account': name, 'asset': ev['asset'], 'qty': ev['qty'],
                         'cost_per_unit': ev['amount'] / ev['qty'], 'qty_remaining': ev['qty'],
                         'status': 'open', 'note': ''})
            continue
        for p in _consume(lots, ev['asset'], ev['qty'], ev['amount'], ev['ts']):
            # one order often fills in several slices: same order + same dates = one line
            key = (ev['order_id'], ev['asset'], p['acquired'], ev['ts'].date(), p['term'])
            m = merged.setdefault(key, {**p, 'qty': 0.0, 'cost': 0.0, 'proceeds': 0.0, 'ts': ev['ts']})
            for k in ('qty', 'cost', 'proceeds'):
                m[k] += p[k]
    rows = [_disposal_row(name, asset, m['qty'], acquired, _ts(m['ts']), sold.isoformat(),
                          m['proceeds'], m['cost'], term, kinds.get(order_id, 'exit'), order_id,
                          '' if acquired else 'BASIS UNKNOWN (no purchase on record) — supply cost basis')
            for (order_id, asset, acquired, sold, term), m in merged.items()]
    for lot in lots:
        for k in ('qty', 'cost_per_unit', 'qty_remaining'):
            lot[k] = f'{lot[k]:.10f}'
    _write(lots_path(name), LOT_FIELDS, lots)
    _write(disposals_path(name), DISPOSAL_FIELDS, rows)


def simulate_sale(name: str, asset: str, qty: float, price: float) -> dict:
    """What selling `qty` now would realize against the open lots. Writes nothing."""
    pieces = _consume(open_lots(name), asset, qty, qty * price, _now_et())
    gain = {'short': 0.0, 'long': 0.0}
    for p in pieces:
        gain[p['term']] += p['proceeds'] - p['cost']
    return {'gain': gain, 'basis_unknown': any(p['acquired'] is None for p in pieces)}


def _disposal_row(name, asset, qty, acquired, sold_ts, sold_date, proceeds, cost,
                  term, kind, order_id, note) -> dict:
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
        'acquired': acquired.isoformat() if acquired else 'UNKNOWN',
        'sold': sold_date, 'proceeds': round(proceeds, 2), 'cost_basis': round(cost, 2),
        'gain_loss': round(gain, 2), 'term': term,
        'fed_tax': round(fed_tax, 2), 'state_tax': round(state_tax, 2),
        'est_tax': round(gain * rate, 2), 'kind': kind,
        'order_id': order_id, 'note': note,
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
