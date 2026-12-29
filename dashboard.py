"""
dashboard.py — live status dashboard for the Risk Gate agent.

Shows, through the Alpaca MCP server: account equity + P&L, open option
positions, recent orders, and the agent's recent decisions (from the trade log).
Auto-refreshes. Read-only — it never places trades.

Run:   .venv/bin/python dashboard.py    →   http://localhost:8095
"""
from __future__ import annotations
import os, csv, asyncio, json, time, re, hmac, secrets
from datetime import datetime, timedelta as td
from zoneinfo import ZoneInfo
from flask import Flask, jsonify, render_template, request, abort, make_response, redirect
import config as C
import capital
from mcp_client import mcp_session, account, option_positions, crypto_positions, call, _rows
from accounts import ACCOUNT_A, ACCOUNT_B, ACCOUNTS

app = Flask(__name__)
_cache = {'t': 0.0, 'data': None}
_chart = {'t': 0.0, 'data': None}

# Access gate. Local runs bind 127.0.0.1 and may stay open; a public deploy (a host
# like Render sets $PORT and we bind 0.0.0.0) MUST have a token or we refuse to boot —
# so account data is never world-readable by accident (fail-closed).
DASH_TOKEN = os.getenv('DASH_TOKEN', '')
_PUBLIC = bool(os.getenv('PORT'))          # a host provides $PORT → we're internet-facing

if _PUBLIC and not DASH_TOKEN:
    raise SystemExit(
        "Refusing to start: $PORT is set (public deploy) but DASH_TOKEN is unset. "
        "Set DASH_TOKEN so the dashboard isn't world-readable, then redeploy.")


def _token_ok(val: str) -> bool:
    """Constant-time compare — no timing side-channel on the token."""
    return bool(val) and hmac.compare_digest(str(val), DASH_TOKEN)


@app.before_request
def _gate():
    if not DASH_TOKEN:
        return                              # local, intentionally open (localhost-bound)
    # Preferred: token via header or the httponly cookie — never lands in logs/history.
    if _token_ok(request.headers.get('X-Dash-Token', '')) or \
       _token_ok(request.cookies.get('dash_token', '')):
        return
    # First browser visit may pass ?token=… — accept it ONCE, stash it in an httponly
    # cookie, and redirect to a clean URL so the secret doesn't linger in the address
    # bar, history, or access logs on later requests.
    if _token_ok(request.args.get('token', '')):
        resp = make_response(redirect(request.path))
        resp.set_cookie('dash_token', DASH_TOKEN, httponly=True,
                        secure=_PUBLIC, samesite='Strict', max_age=7 * 24 * 3600)
        return resp
    abort(403)


def market_status() -> str:
    et = datetime.now(ZoneInfo('America/New_York'))
    open_ = et.weekday() < 5 and (et.hour, et.minute) >= (9, 30) and et.hour < 16
    return 'OPEN' if open_ else 'CLOSED'


def read_decisions(n: int = 14) -> list:
    """Recent agent decisions from the committed journals (activity.csv = A,
    activity-B.csv = B) — the trade log is cloud-only/ephemeral, the journal is what
    the workflows commit back. Merged, newest first. Reflects the last `git pull`."""
    here = os.path.dirname(__file__)
    rows = []
    for fn, default_acct in (('activity.csv', 'A'), ('activity-B.csv', 'B')):
        path = os.path.join(here, fn)
        if not os.path.exists(path):
            continue
        try:
            for r in csv.DictReader(open(path)):
                rows.append({'ts': r.get('timestamp_et', ''),
                             'acct': r.get('account') or default_acct,
                             'summary': r.get('summary', '')})
        except Exception:
            pass
    rows.sort(key=lambda r: r['ts'])
    return rows[-n:][::-1]


def _f(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def _short_sym(sym: str) -> str:
    """Compact display: 'AAPL261016C00330000' → 'AAPL 330C'; 'ETHUSD'/'ETH/USD' → 'ETH'."""
    s = str(sym or '')
    m = re.match(r'^([A-Z]+)(\d{6})([CP])(\d{8})$', s)
    if m:
        return f"{m.group(1)} {int(m.group(4)) / 1000:g}{m.group(3)}"
    if s.replace('/', '').upper().endswith('USD'):
        return s.replace('/', '')[:-3]
    return s


def fmt_pos(p: dict) -> dict:
    return {'symbol': _short_sym(p.get('symbol', '')),
            'qty': p.get('qty'), 'value': _f(p.get('market_value')),
            'pl': _f(p.get('unrealized_pl')), 'plpc': _f(p.get('unrealized_plpc')) * 100}


def fmt_order(o: dict) -> dict:
    return {'symbol': o.get('symbol'), 'side': o.get('side'), 'qty': o.get('qty'),
            'type': o.get('order_type') or o.get('type'), 'status': o.get('status'),
            'time': (o.get('submitted_at') or o.get('created_at') or '')[:19].replace('T', ' ')}


async def _fetch_b():
    """Account B headline numbers + its positions (options + crypto)."""
    async with mcp_session(ACCOUNT_B) as s:
        a = await account(s)
        pos = await option_positions(s) + await crypto_positions(s)
    # B's own starting amount (its value when it became crypto-only), the same one Discord uses
    eq, start = _f(a.get('equity')), capital.contributed('B')
    w = capital.withdrawn('B')
    working = eq - w
    nums = {'equity': eq, 'cash': _f(a.get('cash')), 'start': start,
            'pl': eq - start, 'pl_pct': (eq - start) / start * 100 if start else 0,
            'withdrawn': w, 'working': working,
            'true_return_pct': capital.true_return('B', eq) * 100,
            'cashout_on': C.ENABLE_CASHOUT}
    return nums, pos


async def _fetch_live():
    async with mcp_session() as s:
        acct = await account(s)
        pos = await option_positions(s)
        try:
            orders = _rows(await call(s, 'get_orders', {'status': 'all', 'limit': 15}))
        except Exception:
            orders = []
        return acct, pos, orders


def build_status() -> dict:
    now = time.time()
    if _cache['data'] and now - _cache['t'] < 15:
        return _cache['data']
    keyed = bool(C.ALPACA_API_KEY) and not C.ALPACA_API_KEY.lower().startswith('your_')
    data = {'mode': C.MODE, 'market': market_status(),
            'updated': datetime.now().strftime('%H:%M:%S'),
            'connected': False, 'account': None, 'positions': [], 'orders': [],
            'log': read_decisions()}
    if keyed:
        try:
            acct, pos, orders = asyncio.run(_fetch_live())
            eq, start = _f(acct.get('equity')), C.ACCOUNT_START
            data['connected'] = True
            data['account'] = {
                'start': start, 'equity': eq, 'cash': _f(acct.get('cash')),
                'buying_power': _f(acct.get('buying_power')),
                'options_bp': _f(acct.get('options_buying_power')),
                'pl': eq - start, 'pl_pct': (eq - start) / start * 100 if start else 0}
            data['positions'] = [fmt_pos(p) for p in pos]
            data['orders'] = [fmt_order(o) for o in orders][:15]
            try:
                data['accountB'], bpos = asyncio.run(_fetch_b())
                data['positionsB'] = [fmt_pos(p) for p in bpos]
            except Exception as e:
                data['accountB_err'] = str(e)[:200]
        except Exception as e:
            data['error'] = str(e)[:200]
    _cache.update(t=now, data=data)
    return data


# Equity curve source = the 24/7 CONTINUOUS hourly series (weekends included), keyed by
# unix seconds. Two parts merged: (1) the growing local archive (unlimited history —
# research/equity_hourly*.csv, written daily by collect_hourly.py) and (2) a live Alpaca
# fetch for the freshest hours not yet archived. This is why weekend crypto moves show up
# on the one main chart and why it keeps history past Alpaca's rolling 28-day window.
_ARCHIVE = {'A': 'research/equity_hourly.csv', 'B': 'research/equity_hourly-B.csv'}
# Sanity band — Alpaca's `continuous` mode glitches when its window reaches the account's
# funding cashflow: it adds base_value and ~doubles equity. We request 25D (clear of it)
# AND drop any point outside this band, so a glitch can never corrupt the chart.
_SANE_HI = C.ACCOUNT_START * 1.5
_SANE_LO = C.ACCOUNT_START * 0.3
_sane = lambda v: v is not None and _SANE_LO < v < _SANE_HI


def _read_archive(rel: str) -> dict:
    """Archived hourly points {unix_ts: equity} — empty until the collector has run."""
    out, path = {}, os.path.join(os.path.dirname(__file__), rel)
    if os.path.exists(path):
        try:
            for r in csv.DictReader(open(path)):
                v = _f(r['equity'])
                if _sane(v):
                    out[int(r['timestamp'])] = v
        except Exception:
            pass
    return out


async def _live_continuous(acct) -> dict:
    """Freshest 24/7 hourly points from Alpaca {unix_ts: equity}, RAW. Uses 25D (not the
    28D max) to dodge the funding-date glitch. Cleaning happens in build_chart against the
    daily truth-anchor (which can REPLACE a glitched hour, not just drop it → no holes)."""
    async with mcp_session(acct) as s:
        h = await call(s, 'get_portfolio_history',
                       {'period': '25D', 'timeframe': '1H',
                        'intraday_reporting': 'continuous'})
    if not isinstance(h, dict):
        return {}
    ts, eq = h.get('timestamp') or [], h.get('equity') or []
    return {int(t): _f(e) for t, e in zip(ts, eq) if e}


async def _daily_truth(acct) -> dict:
    """Alpaca's DAILY (1D) equity {unix_ts: equity}. The reliable source of truth — unlike
    the hourly feed, it does NOT double-count cashflows (deposits, option exercises). Used
    both to anchor-check the hourly points and to fill gaps the glitch leaves behind.
    See docs/INCIDENT_chart_equity_glitch.md."""
    async with mcp_session(acct) as s:
        h = await call(s, 'get_portfolio_history', {'period': '3M', 'timeframe': '1D'})
    if not isinstance(h, dict):
        return {}
    return {int(t): _f(e) for t, e in zip(h.get('timestamp') or [], h.get('equity') or []) if e}


async def _daily_equity(acct) -> list:
    """Real daily equity as an ordered [(unix_ts, equity), ...] — the what-if simulator's
    only data source (read-only; it never trades)."""
    d = await _daily_truth(acct)
    return [(t, d[t]) for t in sorted(d)]


def build_chart() -> dict:
    now = time.time()
    if _chart['data'] and now - _chart['t'] < 60:
        return _chart['data']
    et = ZoneInfo('America/New_York')
    _dayof = lambda ts: datetime.fromtimestamp(ts, et).date()
    _TOL = 0.20          # hourly may differ from the day's close by at most this (intraday)
    series, errs = {}, {}
    for key, acct in (('A', ACCOUNT_A), ('B', ACCOUNT_B)):
        pts = _read_archive(_ARCHIVE[key])               # unlimited history from disk
        try:
            pts.update(asyncio.run(_live_continuous(acct)))  # + freshest live hours
        except Exception as e:
            errs[key + '_err'] = str(e)[:120]
        daily = {}
        try:
            daily = asyncio.run(_daily_truth(acct))      # reliable per-day truth
        except Exception as e:
            errs[key + '_dayerr'] = str(e)[:120]
        # Truth-anchor cleanse. For each hourly point, compare to that day's correct daily
        # value: if it disagrees by more than _TOL it's a cashflow-glitch hour (any size, not
        # just the fixed ceiling) → REPLACE it with the true daily value (no hole). Hours on
        # days with no daily point (weekends, today) have no anchor → keep only if sane.
        day_eq = {_dayof(t): v for t, v in daily.items()}
        clean = {}
        for t, v in pts.items():
            d = _dayof(t)
            if d in day_eq:
                clean[t] = v if abs(v - day_eq[d]) <= _TOL * day_eq[d] else day_eq[d]
            elif _sane(v):
                clean[t] = v
        # Gap-fill: a trading day with a daily value but NO hourly point at all still gets
        # its correct daily value (so a fully-missing glitch day is never a blank).
        covered = {_dayof(t) for t in clean}
        for t, v in daily.items():
            if _dayof(t) not in covered:
                clean[t] = v
        series[key] = clean
    A, B = series['A'], series['B']
    stamps = sorted(set(A) | set(B))                     # shared axis, hourly (unix secs)
    # Labels/tooltips in US MARKET TIME (ET), same for every viewer regardless of location.
    labels = [f"{(d := datetime.fromtimestamp(t, et)):%b} {d.day}" for t in stamps]  # x-axis
    tips = [f"{datetime.fromtimestamp(t, et):%b %d, %I%p}".replace(' 0', ' ') for t in stamps]

    # Carry-forward fill of internal holes. A glitch on a WEEKEND (Alpaca's daily feed has no
    # Sat/Sun points, so the truth-anchor can't replace it there) leaves a hole after the
    # sanity band drops the inflated value. An options/stock account doesn't trade weekends,
    # so its equity is genuinely flat across them — hold the last real value. Leading nulls
    # (before an account existed, e.g. B) stay null so its line still starts later.
    def _ffill(acct):
        out, last = [], None
        for t in stamps:
            v = acct.get(t)
            if v is not None:
                last = v
            out.append(last)
        return out

    out = {'start': C.ACCOUNT_START, 'labels': labels, 'tips': tips,
           'A': _ffill(A), 'B': _ffill(B), **errs}
    _chart.update(t=now, data=out)
    return out


@app.route('/')
def index():
    return render_template('dashboard.html')

@app.route('/api/status')
def api_status():
    return jsonify(build_status())

@app.route('/api/chart')
def api_chart():
    return jsonify(build_chart())


# ── cash-out (rehearsal) — OFF unless ENABLE_CASHOUT=1 ─────────────────────────
# facts/preview are read-only; confirm is the only acting route: POST-only, paper-only
# (guarded inside cashout.execute), and it must echo a single-use nonce that a matching
# preview just issued — so no stray click, prefetch, or GET can ever move money.
_nonces: dict[str, dict] = {}        # token → {acct, amount, rate, t}
_NONCE_TTL = 180                     # seconds


def _cashout_gate():
    if not C.ENABLE_CASHOUT:
        abort(404)                   # feature invisible unless explicitly enabled


def _acct_or_404(name: str):
    acct = ACCOUNTS.get(str(name).upper())
    if not acct:
        abort(404)
    return acct


@app.route('/api/cashout/facts')
def api_cashout_facts():
    _cashout_gate()
    import cashout
    acct = _acct_or_404(request.args.get('acct', 'B'))
    try:
        f = asyncio.run(cashout.facts(acct))
        f['default_rate'] = C.CASHOUT_TAX_RATE_DEFAULT
        f['ledger'] = capital.ledger(acct.name)
        return jsonify(f)
    except Exception as e:
        return jsonify({'error': str(e)[:200]}), 502


@app.route('/api/cashout/preview')
def api_cashout_preview():
    _cashout_gate()
    import cashout
    acct = _acct_or_404(request.args.get('acct', 'B'))
    try:
        amount = float(request.args.get('amount', 0))
        rate = request.args.get('rate')
        rate = float(rate) if rate not in (None, '') else None
    except ValueError:
        return jsonify({'error': 'amount/rate must be numbers'}), 400
    try:
        p = asyncio.run(cashout.preview(acct, amount, rate))
    except Exception as e:
        return jsonify({'error': str(e)[:200]}), 502
    if not p.get('error'):
        tok = secrets.token_urlsafe(16)
        _nonces[tok] = {'acct': acct.name, 'amount': round(amount, 2),
                        'rate': p['tax_rate'], 't': time.time()}
        p['nonce'] = tok
    return jsonify(p)


@app.route('/api/cashout/confirm', methods=['POST'])
def api_cashout_confirm():
    _cashout_gate()
    import cashout
    body = request.get_json(silent=True) or {}
    tok = str(body.get('nonce', ''))
    rec = _nonces.pop(tok, None)     # single-use: consume immediately
    if not rec or time.time() - rec['t'] > _NONCE_TTL:
        return jsonify({'error': 'preview expired — review the numbers again'}), 409
    acct = _acct_or_404(rec['acct'])
    try:
        p = asyncio.run(cashout.execute(acct, rec['amount'], rec['rate']))
        return jsonify(p)
    except Exception as e:
        return jsonify({'error': str(e)[:200]}), 502


@app.route('/api/simulate')
def api_simulate():
    """What-if contribution simulator (read-only, independent of the agent). Pulls an
    account's REAL daily returns and runs them through simulator.py — History mode applies
    the real past returns to a deposit schedule; Forward mode projects a RANGE (formula
    band + Monte-Carlo cone), never a prediction. See docs/DESIGN_whatif_simulator.md."""
    import statistics, simulator
    et = ZoneInfo('America/New_York')
    acct = ACCOUNT_B if request.args.get('account', 'B').upper() == 'B' else ACCOUNT_A
    mode = request.args.get('mode', 'history')
    add = _f(request.args.get('add'), 2000.0)
    every = max(1, int(_f(request.args.get('every_days'), 30)))
    try:
        series = asyncio.run(_daily_equity(acct))
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)[:140]})
    eqs = [e for _, e in series]
    if len(eqs) < 3:
        return jsonify({'ok': False, 'error': 'not enough history yet'})
    start = _f(request.args.get('start')) or eqs[-1]      # default: last recorded equity
    rets = [eqs[i] / eqs[i - 1] - 1 for i in range(1, len(eqs)) if eqs[i - 1]]

    if mode == 'history':
        res = simulator.simulate_history(rets, start, add, every)
        labels = [f"{(d := datetime.fromtimestamp(t, et)):%b} {d.day}" for t, _ in series]
        return jsonify({'ok': True, 'mode': 'history', 'start': round(start, 2),
                        'labels': labels, **res})

    horizon_days = max(30, int(_f(request.args.get('horizon_days'), 1825)))
    mu = _f(request.args.get('annual_return'), 0.0) / 100.0 / 365.0    # assumption → daily
    sigma = statistics.pstdev(rets) if len(rets) > 1 else 0.01         # real daily volatility
    res = simulator.simulate_forward(start, add, every, horizon_days, mu, sigma)
    today = datetime.now(et)
    labels = [f"{(today + td(days=d)):%b %Y}" for d in res.pop('days')]
    return jsonify({'ok': True, 'mode': 'forward', 'start': round(start, 2),
                    'sigma_daily': round(sigma, 5), 'labels': labels, **res})


if __name__ == '__main__':
    port = int(os.getenv('PORT', 8095))   # Render/hosts provide $PORT
    # Local runs bind to localhost only (don't expose account data on the LAN).
    # A host (Render) sets $PORT, so there we bind 0.0.0.0 so it's routable.
    host = '0.0.0.0' if os.getenv('PORT') else '127.0.0.1'
    print(f"\n  Risk Gate — live status dashboard")
    print(f"  Open:  http://localhost:{port}\n")
    app.run(host=host, port=port, debug=False, threaded=True)
