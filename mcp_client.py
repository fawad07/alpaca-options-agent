"""
mcp_client.py — thin async wrapper around Alpaca's MCP server.
The agent opens ONE session per run and calls tools through it.
Alpaca wraps results as {"_alpaca_mcp_security":..., "data": ...}; we unwrap `data`.
"""
from __future__ import annotations
import asyncio, json, re, time
from contextlib import asynccontextmanager
from mcp import ClientSession
from mcp.client.stdio import stdio_client
from mcp_test import server_params   # reuse the paper-keyed server launch


class BrokerError(RuntimeError):
    """Alpaca (or its MCP server) said NO. `maybe_sent` is True when we can't be sure the
    request didn't go through (a timeout, a 5xx) — never blindly retry an order then."""
    def __init__(self, msg: str, maybe_sent: bool = False, order_id: str | None = None):
        super().__init__(msg)
        self.maybe_sent, self.order_id = maybe_sent, order_id


def _parse(result):
    for c in result.content:
        text = getattr(c, 'text', None)
        if text:
            try:
                obj = json.loads(text)
                return obj.get('data', obj) if isinstance(obj, dict) else obj
            except Exception:
                return text
    return None


@asynccontextmanager
async def mcp_session(account=None):
    """Open an MCP session for `account` (defaults to the single ALPACA_* account)."""
    try:
        async with stdio_client(server_params(account)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
    except Exception as e:
        # The MCP library wraps errors in a group whose text hides the real reason. Unwrap it.
        while len(getattr(e, 'exceptions', ())) == 1:
            e = e.exceptions[0]
        raise e


async def call(session, tool: str, args: dict | None = None):
    """Call one MCP tool and return its data. A refusal RAISES BrokerError — it must never
    look like success. Refusals arrive in two shapes: most tools set `isError`; the order
    tools return a normal result whose data is {"error": {...}}."""
    result = await session.call_tool(tool, args or {})
    data = _parse(result)
    if getattr(result, 'isError', False):
        text = str(data)
        raise BrokerError(f'{tool}: {text[:300]}',
                          maybe_sent=not re.search(r'HTTP error 4\d\d', text))
    if isinstance(data, dict) and isinstance(data.get('error'), dict):
        status = str(data['error'].get('http_status') or '')
        raise BrokerError(f"{tool}: {str(data['error'])[:300]}",
                          maybe_sent=not status.startswith('4'))
    return data


# ── high-level helpers the agent uses ─────────────────────────
import datetime as _dt


async def account(session) -> dict:
    return await call(session, 'get_account_info') or {}


async def assert_paper_account(session) -> None:
    """Refuse unless the account on THIS live connection is a paper account. Asks Alpaca
    rather than trusting a setting: paper account numbers start with 'PA'. Fails closed."""
    number = str((await account(session)).get('account_number') or '')
    if not number.startswith('PA'):
        raise RuntimeError('refused: Alpaca did not identify this as a PAPER account '
                           '(account number does not start with "PA"). Nothing was sold.')


def _rows(data) -> list:
    """Alpaca's MCP wraps list payloads as {"data": {"result": [...]}}; older
    shapes used a bare list or a 'positions'/'orders' key. Handle them all."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return data.get('result') or data.get('positions') or data.get('orders') or []
    return []


async def all_positions(session) -> list:
    """Everything the account holds: options, coins and shares."""
    return _rows(await call(session, 'get_all_positions'))


# ── "stay in cash" flag ───────────────────────────────────────
# A watchlist with this name on the Alpaca account means: buy nothing. It lives at Alpaca so the cloud run and this
# computer see the same flag. Alpaca's own suspend_trade setting would also block sells and stop orders.
PAUSE_LIST = 'RISK-GATE-PAUSED'


async def _pause_ids(session) -> list:
    data = await call(session, 'get_watchlists')
    if not isinstance(data, list) and not (isinstance(data, dict) and isinstance(data.get('result'), list)):
        raise BrokerError('could not read the pause flag')
    return [w['id'] for w in _rows(data) if w.get('name') == PAUSE_LIST]


async def is_paused(session) -> bool:
    return bool(await _pause_ids(session))


async def set_pause(session, on: bool) -> None:
    """Turn the flag on or off, then check with Alpaca that it worked. Raises if it didn't."""
    ids = await _pause_ids(session)
    if on and not ids:
        await call(session, 'create_watchlist', {'name': PAUSE_LIST})
    for i in [] if on else ids:
        await call(session, 'delete_watchlist_by_id', {'watchlist_id': i})
    if await is_paused(session) != on:
        raise BrokerError('Alpaca did not save the pause flag')


async def option_positions(session) -> list:
    rows = _rows(await call(session, 'get_all_positions'))
    return [p for p in rows if 'option' in str(p.get('asset_class', '')).lower()]


async def find_atm_contract(session, underlying: str, right: str, price: float,
                            min_dte: int, max_dte: int, target_dte: int = 30) -> dict | None:
    """Pick the tradable contract nearest to at-the-money, at the expiration
    closest to `target_dte` within the [min_dte, max_dte] window."""
    today = _dt.date.today()
    lo = (today + _dt.timedelta(days=min_dte)).isoformat()
    hi = (today + _dt.timedelta(days=max_dte)).isoformat()
    data = await call(session, 'get_option_contracts', {
        'underlying_symbols': underlying, 'type': right, 'status': 'active',
        'expiration_date_gte': lo, 'expiration_date_lte': hi,
        'strike_price_gte': round(price * 0.90), 'strike_price_lte': round(price * 1.10),
        'limit': 500,
    })
    lst = [c for c in (data or {}).get('option_contracts', []) if c.get('tradable')]
    if not lst:
        return None
    target = today + _dt.timedelta(days=target_dte)
    exps = {c['expiration_date'] for c in lst}
    best_exp = min(exps, key=lambda e: abs(_dt.date.fromisoformat(e) - target))
    cands = [c for c in lst if c['expiration_date'] == best_exp]
    return min(cands, key=lambda c: abs(float(c['strike_price']) - price))


async def option_premium(session, option_symbol: str) -> float | None:
    data = await call(session, 'get_option_snapshot', {'symbols': option_symbol})
    snap = (data or {}).get('snapshots', {}).get(option_symbol, {})
    q = snap.get('latestQuote') or {}
    bid, ask = q.get('bp'), q.get('ap')
    if bid and ask and ask > 0:
        return (float(bid) + float(ask)) / 2
    t = snap.get('latestTrade') or {}
    if t.get('p'):
        return float(t['p'])
    db = snap.get('dailyBar') or {}
    return float(db['c']) if db.get('c') else None


async def buy_option(session, option_symbol: str, qty: int) -> dict:
    return await call(session, 'place_option_order', {
        'symbol': option_symbol, 'qty': str(qty), 'side': 'buy',
        'type': 'market', 'time_in_force': 'day', 'position_intent': 'buy_to_open'})


async def close_option(session, option_symbol: str, percentage: float = 100.0) -> dict:
    return await call(session, 'close_position',
                      {'symbol_or_asset_id': option_symbol, 'percentage': percentage})


# ── sell and CONFIRM (cash-out / flatten) ─────────────────────
_DEAD = {'canceled', 'expired', 'rejected', 'suspended', 'done_for_day'}


async def submit_close(session, symbol: str, percentage: float = 100.0,
                       tries: int = 3, pause: float = 2.0) -> str:
    """Submit a close and return its order id. Retries only a definite refusal — right after
    cancelling stops, Alpaca can briefly still hold the coins. Never retries a maybe-sent one."""
    for attempt in range(1, tries + 1):
        try:
            order = await call(session, 'close_position',
                               {'symbol_or_asset_id': symbol, 'percentage': percentage})
            break
        except BrokerError as e:
            if e.maybe_sent or attempt == tries:
                raise
            await asyncio.sleep(pause)
    oid = order.get('id') if isinstance(order, dict) else None
    if not oid:
        raise BrokerError(f'close {symbol}: no order id came back, so the sale cannot be '
                          'confirmed', maybe_sent=True)
    return str(oid)


async def wait_filled(session, order_id: str, timeout: float = 30.0, poll: float = 1.0) -> dict:
    """Return the order once it is completely filled; raise BrokerError if it dies or is
    still unfilled at the timeout. An ACCEPTED order is not a sale — only a fill is."""
    deadline, status, filled = time.monotonic() + timeout, 'unknown', '0'
    while True:
        try:
            o = await call(session, 'get_order_by_id', {'order_id': order_id}) or {}
            status, filled = str(o.get('status')), o.get('filled_qty') or '0'
        except BrokerError:
            o = {}                                    # a failed look-up: keep checking
        if o and status == 'filled':
            return o
        if status in _DEAD or time.monotonic() >= deadline:
            e = BrokerError(f'order not completely filled (status {status}, filled '
                            f'{filled})', maybe_sent=True, order_id=order_id)
            e.filled, e.dead = float(filled), status in _DEAD      # dead: no more of it can fill
            raise e
        await asyncio.sleep(poll)


async def activities(session, kind: str, page_size: int = 100) -> list:
    """EVERY account activity of one type (e.g. 'FILL', 'CFEE'), oldest first, all pages."""
    out, seen, token = [], set(), None
    while True:
        args = {'activity_types': [kind], 'direction': 'asc', 'page_size': page_size}
        if token:
            args['page_token'] = token
        data = await call(session, 'get_account_activities', args)
        rows = _rows(data)
        if not rows and data not in (None, [], {}, {'result': []}):
            raise BrokerError(f'unexpected {kind} activity format: {str(data)[:120]}')
        fresh = [r for r in rows if r['id'] not in seen]
        seen.update(r['id'] for r in fresh)
        out += fresh
        if len(rows) < page_size or not fresh:
            return out
        token = rows[-1]['id']


# ── crypto spot (v2) ──────────────────────────────────────────
async def crypto_positions(session) -> list:
    rows = _rows(await call(session, 'get_all_positions'))
    return [p for p in rows if 'crypto' in str(p.get('asset_class', '')).lower()
            or '/' in str(p.get('symbol', ''))]


async def buy_crypto(session, symbol: str, qty: float, client_order_id: str) -> dict:
    """client_order_id carries the strategy label (strategies.order_id)."""
    return await call(session, 'place_crypto_order', {
        'symbol': symbol, 'qty': str(qty), 'side': 'buy',
        'type': 'market', 'time_in_force': 'gtc', 'client_order_id': client_order_id})


async def buy_orders(session, all_pages: bool = False) -> list:
    """Finished buy orders, newest first: the latest 500, or every one."""
    out, args = [], {'status': 'closed', 'side': 'buy', 'direction': 'desc', 'limit': 500}
    while True:
        rows = _rows(await call(session, 'get_orders', args))
        out += rows
        if not all_pages or len(rows) < 500:
            return [o for o in out if o.get('side') == 'buy']
        args = {**args, 'before_order_id': rows[-1]['id']}


async def bought_today(session, count_as: float) -> float:
    """Dollars of buys since midnight New York time, from Alpaca's own orders. A buy that is still open, or
    whose price or time can't be read, counts as `count_as` (a full buy), never as nothing."""
    from zoneinfo import ZoneInfo
    data = await call(session, 'get_orders', {'status': 'all', 'side': 'buy', 'direction': 'desc', 'limit': 500})
    if not isinstance(data, (dict, list)):
        raise BrokerError("could not read today's orders")
    ny, total = ZoneInfo('America/New_York'), 0.0
    for o in _rows(data):
        if o.get('side') != 'buy':
            continue
        when = o.get('filled_at') or o.get('submitted_at') or o.get('created_at')
        if when and _dt.datetime.fromisoformat(str(when).replace('Z', '+00:00')).astimezone(ny).date() \
                != _dt.datetime.now(ny).date():
            continue
        qty, price = float(o.get('filled_qty') or 0), float(o.get('filled_avg_price') or 0)
        finished = o.get('status') in ('filled', 'canceled', 'expired', 'rejected')
        unclear = not finished or not when or (qty > 0 and price <= 0)
        total += max(qty * price, count_as) if unclear else qty * price
    return total


async def net_transfers(session, last_close_day) -> float:
    """Dollars put in minus dollars taken out, dated after `last_close_day` (Alpaca's `balance_asof`). Raises
    if it can't be read. Covers dollars only: coins moved to or from a wallet are not in these records."""
    day = _dt.date.fromisoformat(str(last_close_day)[:10])
    kinds = ('CSD', 'CSW', 'JNLC', 'ACATC')              # deposit, withdrawal, cash journal, broker transfer
    data = await call(session, 'get_account_activities',
                      {'activity_types': list(kinds), 'direction': 'desc', 'page_size': 100})
    if not isinstance(data, (dict, list)):
        raise BrokerError('could not read deposits and withdrawals')
    total = 0.0
    for r in _rows(data):
        if r.get('activity_type') not in kinds or r.get('status') == 'canceled' \
                or _dt.date.fromisoformat(r['date'][:10]) <= day:
            continue
        amount = float(r['net_amount'])
        total += {'CSD': abs(amount), 'CSW': -abs(amount)}.get(r['activity_type'], amount)
    return total


async def crypto_stop(session, symbol: str, qty: str, stop_price: float,
                      limit_price: float) -> dict:
    """Broker-held stop-loss. Alpaca crypto rejects plain 'stop' — it accepts 'stop_limit',
    so we place a stop_limit whose limit sits just below the stop (fills on the way down)."""
    return await call(session, 'place_crypto_order', {
        'symbol': symbol, 'qty': str(qty), 'side': 'sell', 'type': 'stop_limit',
        'stop_price': str(round(stop_price, 2)), 'limit_price': str(round(limit_price, 2)),
        'time_in_force': 'gtc'})


def _norm(sym: str) -> str:
    return str(sym or '').replace('/', '').upper()


def underlying(sym: str) -> str:
    """The stock an option is on (SPY270122P00730000 → SPY). Anything else comes back unchanged."""
    s = _norm(sym)
    m = re.fullmatch(r'(.+?)\d{6}[CP]\d{8}', s)
    return m[1] if m else s


def to_pair(sym: str) -> str:
    """Position symbols come back as 'ETHUSD'; orders need 'ETH/USD'."""
    s = str(sym or '')
    if '/' not in s and s.upper().endswith('USD'):
        return s[:-3] + '/' + s[-3:]
    return s


async def open_crypto_orders(session, symbol: str | None = None) -> list:
    rows = _rows(await call(session, 'get_orders', {'status': 'open', 'limit': 200}))
    return [o for o in rows if symbol is None or _norm(o.get('symbol')) == _norm(symbol)]


async def cancel_order(session, order_id: str) -> dict:
    return await call(session, 'cancel_order_by_id', {'order_id': order_id})
