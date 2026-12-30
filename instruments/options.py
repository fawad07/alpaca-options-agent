"""
instruments/options.py — OptionsHandler (v2, step 2).

The exact option logic extracted verbatim from agent.run_live (exits by premium
unrealized_plpc vs ±TP/SL; entries via ATM contract selection, premium, risk-sized
contracts, buy-to-open). Behavior is unchanged — this is a pure move.
"""
from __future__ import annotations
import re
import datetime as dt
import config as C
import instruments.base as base
from instruments.base import InstrumentHandler
from mcp_client import (option_positions, find_atm_contract, option_premium,
                        buy_option, wait_filled)


def _dte(expiration_date: str) -> int:
    return (dt.date.fromisoformat(expiration_date) - dt.date.today()).days


def _dte_from_symbol(sym: str):
    """Days-to-expiry from an OCC option symbol (SPY261106C00773000 → 2026-11-06).
    Returns None if `sym` isn't a recognizable option symbol."""
    m = re.match(r'^[A-Z]+(\d{2})(\d{2})(\d{2})[CP]\d{8}$', str(sym or ''))
    if not m:
        return None
    yy, mm, dd = (int(g) for g in m.groups())
    try:
        return (dt.date(2000 + yy, mm, dd) - dt.date.today()).days
    except ValueError:
        return None


class OptionsHandler(InstrumentHandler):
    asset_class = "option"

    def dry_candidate(self, symbol, sig, price, rm) -> dict:
        est = round(price * 0.03, 2)          # rough ATM ~30DTE premium estimate
        qty = rm.size_contracts(est)
        if qty < 1:
            return {'ok': False, 'note': f'1 lot (~${est*100:,.0f}) exceeds risk cap'}
        right = 'C' if sig['direction'] == 'bull' else 'P'
        return {'ok': True,
                'label': f"{sig['direction'].upper()} BUY {qty}x ~{round(price)}{right} (~${est}/ct)"}

    async def get_positions(self, s) -> list:
        return await option_positions(s)

    async def _close(self, s, sym, rm) -> int:
        """Close one position; 1 if it was really sold, 0 (reported) if not."""
        return int(await self.sell(s, sym, rm))

    async def manage_exits(self, s, positions, rm) -> int:
        exits_n = 0
        for p in positions:
            sym = p.get('symbol')
            # Time-based exit FIRST: never let an option expire into auto-exercise
            # (an ITM call at expiry becomes 100 shares of stock — see
            # docs/INCIDENT_option_exercise.md). Close it a couple days early regardless
            # of P&L — this captures remaining value and sidesteps exercise entirely.
            dte = _dte_from_symbol(sym)
            if dte is not None and dte <= C.CLOSE_BEFORE_EXPIRY_DAYS:
                print(f"  EXIT {sym}: {dte}d to expiry — force-close (avoid auto-exercise)")
                exits_n += await self._close(s, sym, rm)
                continue
            try:
                plpc = float(p.get('unrealized_plpc', 0))
            except Exception:
                plpc = 0.0
            if plpc >= C.TAKE_PROFIT_PCT:
                print(f"  EXIT {sym}: {plpc:+.0%} — take-profit, closing")
                exits_n += await self._close(s, sym, rm)
            elif plpc <= -C.STOP_LOSS_PCT:
                print(f"  EXIT {sym}: {plpc:+.0%} — stop-loss, closing")
                exits_n += await self._close(s, sym, rm)
        return exits_n

    async def scan_and_enter(self, s, symbol, sig, price, rm):
        ok, why = rm.can_open_new()
        if not ok:
            print(f"  {symbol}: BLOCKED — {why}"); return None
        right = 'call' if sig['direction'] == 'bull' else 'put'
        c = await find_atm_contract(s, symbol, right, price, C.MIN_DTE, C.MAX_DTE)
        if not c:
            print(f"  {symbol}: no suitable contract"); return None
        ok, why = rm.contract_ok(_dte(c['expiration_date']), is_long=True)
        if not ok:
            print(f"  {symbol}: contract rejected — {why}"); return None
        prem = await option_premium(s, c['symbol'])
        if not prem:
            print(f"  {symbol}: no premium quote"); return None
        qty = rm.size_contracts(prem)
        if qty < 1:
            print(f"  {symbol}: 1 lot (${prem*100:,.0f}) exceeds risk cap"); return None
        print(f"  {symbol}: {sig['direction'].upper()} — BUY {qty}x {c['symbol']} @ ~${prem:.2f}"
              f"  ({sig['reason']})")
        try:
            res = await buy_option(s, c['symbol'], qty)
        except Exception as e:
            if not getattr(e, 'maybe_sent', True):
                self.warn(f"{symbol}: buy refused: {str(e)[:160]}")
                return None
            rm.open_positions += 1                  # it may exist, so it takes a slot this run
            self.warn(f"{symbol}: buy sent but NOT confirmed, check Alpaca: {str(e)[:160]}")
            return None
        from agent import log            # lazy import avoids a circular import at load
        log({'symbol': symbol, 'contract': c['symbol'], 'qty': qty, 'premium': prem,
             'signal': sig, 'order_result': str(res)[:400], 'mode': 'LIVE_PAPER'})
        got = qty                                   # an accepted order is not a buy yet: wait for the fill
        try:
            await wait_filled(s, str((res or {}).get('id')), timeout=base.FILL_WAIT)
        except Exception as e:
            got = int(getattr(e, 'filled', 0))
            if not got and getattr(e, 'dead', False):
                self.warn(f"{symbol}: NOT bought: {str(e)[:160]}")
                return None
            if got < qty:
                self.warn(f"{symbol}: buy sent but only {got} of {qty} confirmed, check Alpaca" if got else
                          f"{symbol}: buy sent but NOT confirmed, check Alpaca: {str(e)[:160]}")
        rm.open_positions += 1
        return f"{got if got == qty else f'{got} of {qty}'}x {symbol} {right}" if got else None
