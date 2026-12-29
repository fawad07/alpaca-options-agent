"""
instruments/crypto.py — CryptoSpotHandler (v2, steps 4–6).

Crypto is LONG-ONLY spot. Alpaca crypto rejects plain 'stop' orders but accepts
'stop_limit', and has NO OCO/bracket — so each entry gets a broker-held STOP_LIMIT
(downside protection), while the TAKE-PROFIT is agent-managed (cancel the stop, then
market-close when the target is hit). Verified live on account B (2026-09-12).

`plan_entry` is pure/session-free (used by the DRY preview + LIVE entry).
"""
from __future__ import annotations
import asyncio
from decimal import Decimal, ROUND_DOWN
import config as C
import strategies as ST
from instruments.base import InstrumentHandler
from mcp_client import (crypto_positions, buy_crypto, buy_orders, crypto_stop,
                        open_crypto_orders, cancel_order, _norm, to_pair,
                        BrokerError)


def _sell_qty(available) -> str:
    """The full available balance at Alpaca's 9-decimal precision. NEVER rounds up (a stop for
    more than you hold is rejected), and never cuts deeper than 9 decimals: the old 6-decimal cut
    left a speck of the coin behind after every stop. Exact decimals, so pass the broker's text."""
    return format(Decimal(str(available)).quantize(Decimal('1e-9'), rounding=ROUND_DOWN), 'f')


def _is_leftover(p: dict) -> bool:
    """A speck left after a sale: worth less than CRYPTO_LEFTOVER_USD both now AND at the price
    paid. A crashed position isn't one, and if no value is known it counts as a real holding."""
    qty = abs(float(p.get('qty') or 0))
    value = max(abs(float(p.get('market_value') or 0)), qty * float(p.get('avg_entry_price') or 0))
    return 0 < value < C.CRYPTO_LEFTOVER_USD


class CryptoSpotHandler(InstrumentHandler):
    asset_class = "crypto"

    def __init__(self):
        super().__init__()
        self.labels: dict = {}     # held coin -> strategy label; None if its order has no readable one
        self.sold: list = []       # what this run sold, for the journal

    def wants(self, sig) -> bool:
        return sig.get('direction') == 'bull'             # long-only spot: no shorting

    def dry_candidate(self, symbol, sig, price, rm) -> dict:
        plan = self.plan_entry(symbol, sig, price, rm)
        if not plan:
            return {'ok': False, 'note': 'no long entry / too small'}
        ok, why = rm.spend_ok(plan['notional'])
        if not ok:
            return {'ok': False, 'note': why}
        rm.count_buy(plan['notional'])
        return {'ok': True,
                'label': (f"BULL BUY {plan['qty']:.4f} (~${plan['notional']:,.0f}) @ ${price:,.2f}"
                          f" · stop_limit ${plan['stop_price']:,.2f} / sells {plan['sells']} [{plan['label']}]")}

    # ── pure planning (no session, capacity-agnostic) ─────────
    def plan_entry(self, symbol: str, sig: dict, price: float, rm) -> dict | None:
        if sig.get('direction') != 'bull':
            return None
        qty, notional, worst = rm.size_crypto(
            price, C.CRYPTO_STOP_PCT, C.CRYPTO_MAX_NOTIONAL_PCT)
        if qty <= 0 or notional < 1:
            return None
        stop_price = round(price * (1 - C.CRYPTO_STOP_PCT), 2)
        label = sig.get('strategy', 'MOMENTUM')
        return {'label': label, 'sells': ST.RULES[label].sells,
                'symbol': symbol, 'qty': qty, 'notional': notional, 'price': price,
                'stop_price': stop_price,
                'stop_limit_price': round(stop_price * (1 - C.CRYPTO_STOP_LIMIT_BUFFER), 2),
                'worst_loss': worst}

    # ── live ──────────────────────────────────────────────────
    async def get_positions(self, s) -> list:
        """Real holdings only. A leftover speck must not take a slot or block buying that coin."""
        return [p for p in await crypto_positions(s) if not _is_leftover(p)]

    async def _read_labels(self, s, positions) -> dict:
        """{coin: (label, signal day)} from each held coin's newest filled buy order."""
        out: dict = {}
        if not positions:
            return out
        try:
            orders = [o for o in await buy_orders(s) if float(o.get('filled_qty') or 0) > 0]
        except BrokerError as e:
            print(f"  ⚠️ could not read the strategy labels — {str(e)[:160]}")
            orders = []
        orders.sort(key=lambda o: str(o.get('filled_at') or ''), reverse=True)
        for p in positions:
            coin = _norm(p.get('symbol'))
            newest = next((o for o in orders if _norm(o.get('symbol')) == coin), {})
            out[coin] = ST.read_id(newest.get('client_order_id'))
            if out[coin] is None:
                print(f"  {coin}: no readable label on its buy order — using the MOMENTUM sell rule")
        return out

    async def manage_exits(self, s, positions, rm) -> int:
        """Broker stop_limit covers the downside. Here we (1) handle the AGENT-managed
        sell rule of the strategy that bought the coin (cancel the resting stop, then close)
        plus a backup stop close, then
        (2) ENSURE every remaining position has a resting stop_limit (self-heals if an
        entry-time stop failed to place)."""
        exits_n, gone = 0, set()
        found = await self._read_labels(s, positions)
        self.labels, self.sold = {k: v and v[0] for k, v in found.items()}, []
        for p in positions:
            sym = p.get('symbol')
            label, bought_on = found.get(_norm(sym)) or ('MOMENTUM', None)
            rule = ST.RULES[label]
            try:
                plpc = float(p.get('unrealized_plpc', 0))
            except Exception:
                plpc = 0.0
            hit_stop = plpc <= -C.CRYPTO_STOP_PCT
            hit_tp = rule.take is not None and plpc >= rule.take
            hit_rule = not (hit_tp or hit_stop) and ST.sell_rule_met(label, to_pair(sym), bought_on)
            if hit_tp or hit_stop or hit_rule:
                why = 'stop (backup)' if hit_stop else f'sell rule: {rule.sells}'
                print(f"  EXIT {sym} [{label}]: {plpc:+.0%} — {why}, cancelling resting stop + closing")
                try:
                    for o in await open_crypto_orders(s, sym):
                        await cancel_order(s, o.get('id'))
                except Exception as e:
                    self.warn(f"{sym} NOT sold: could not cancel its stop: {str(e)[:160]}")
                    continue
                if not await self.sell(s, sym):     # still held → re-protected just below
                    continue
                gone.add(_norm(sym))
                rm.open_positions -= 1
                exits_n += 1
                self.labels.pop(_norm(sym), None)
                self.sold.append(f"{to_pair(sym)} [{label}] {plpc:+.0%}")

        # ensure every coin still held is covered by a stop, all of it
        for p in await self.get_positions(s):
            if _norm(p.get('symbol')) not in gone:  # Alpaca's list can lag behind a sale
                await self._protect(s, p)
        return exits_n

    async def _protect(self, s, p) -> None:
        """Put a stop under whatever part of this coin has none. Reports any part left without one."""
        sym, qty = p.get('symbol'), Decimal(str(p.get('qty') or 0))
        entry = float(p.get('avg_entry_price') or 0)
        try:
            covered = sum(Decimal(str(o.get('qty') or 0)) - Decimal(str(o.get('filled_qty') or 0))
                          for o in await open_crypto_orders(s, sym)
                          if o.get('side') == 'sell' and o.get('type') in ('stop_limit', 'market'))

            def tiny(part) -> bool:                 # nothing, or a speck not worth a stop
                return part <= 0 or _is_leftover({**p, 'qty': part, 'market_value':
                                                  float(p.get('market_value') or 0) * float(part / qty)})
            bare = qty - covered
            if tiny(bare):
                return
            free = min(bare, Decimal(str(p.get('qty_available') or 0))) if entry > 0 else Decimal(0)
            if not tiny(bare - free):
                why = 'its purchase price is missing' if entry <= 0 else "Alpaca hasn't released those coins yet"
                self.warn(f"{sym}: NO STOP on {(bare - free).normalize():f} of {qty.normalize():f} (retry next run): {why}")
            if free <= 0:
                return
            sp = round(entry * (1 - C.CRYPTO_STOP_PCT), 2)
            slp = round(sp * (1 - C.CRYPTO_STOP_LIMIT_BUFFER), 2)
            print(f"  PROTECT {sym}: no stop on {bare} of {qty} — placing stop_limit ${sp}→${slp}")
            await crypto_stop(s, to_pair(sym), _sell_qty(free), sp, slp)
        except Exception as e:                      # don't let one coin block the others
            self.warn(f"{sym}: NO STOP IN PLACE on part or all of it (retry next run): {str(e)[:160]}")

    async def scan_and_enter(self, s, symbol, sig, price, rm):
        plan = self.plan_entry(symbol, sig, price, rm)
        if not plan:
            print(f"  {symbol}: no crypto entry (long-only / too small)")
            return None
        ok, why = rm.spend_ok(plan['notional'])
        if not ok:
            print(f"  {symbol}: not bought — {why}")
            return None
        label = plan['label']
        print(f"  {symbol}: [{label}] — BUY {plan['qty']:.4f} (~${plan['notional']:,.0f}) @ ~${price:,.2f}"
              f"  stop_limit ${plan['stop_price']:,.2f}→${plan['stop_limit_price']:,.2f}"
              f"  · sells {plan['sells']} (agent-managed)")
        accepted = True
        try:
            await buy_crypto(s, symbol, plan['qty'], ST.order_id(label, symbol, sig.get('day')))
        except Exception as e:
            if 'client_order_id' in str(e).lower():     # Alpaca already has this buy: one per signal day
                print(f"  {symbol}: {label} already bought this coin on this signal — waiting for a new day")
                return None
            print(f"  {symbol}: ⚠️ buy not confirmed — {str(e)[:160]}")
            if not getattr(e, 'maybe_sent', True):
                return None                         # definitely refused: nothing was bought
            accepted = False                        # unsure (timeout): look for the coins below
        rm.count_buy(plan['notional'])              # sent, or maybe sent: it counts either way
        # wait for the buy to fill AND its qty to become available, then stop that qty
        fqty, held, unread = 0.0, None, None
        for _ in range(8):
            await asyncio.sleep(1.5)
            try:
                held = next((p for p in await self.get_positions(s)
                             if _norm(p.get('symbol')) == _norm(symbol)), None)
                unread = None
            except Exception as e:                  # one failed look must not lose the buy or its stop
                unread = e
                continue
            if held:
                fqty = float(held.get('qty_available') or 0)
                if fqty >= plan['qty'] * 0.99:      # all of it (the fee is taken in coin); a buy can fill in pieces
                    break
        if fqty > 0:
            try:
                await crypto_stop(s, symbol, _sell_qty(held['qty_available']),
                                  plan['stop_price'], plan['stop_limit_price'])
            except Exception as e:
                self.warn(f"{symbol}: NO STOP IN PLACE (retry next run): {str(e)[:160]}")
            if fqty < plan['qty'] * 0.99:
                self.warn(f"{symbol}: only {fqty:g} of {plan['qty']:g} bought so far; any more gets its stop next run")
        elif accepted:
            self.warn(f"{symbol}: NO STOP yet, the coins have not arrived (retry next run)")
        if not accepted and fqty <= 0:
            if unread:
                rm.open_positions += 1              # it may exist, so it takes a slot this run
                raise BrokerError(f'the buy could not be confirmed, check Alpaca ({str(unread)[:80]})')
            return None                             # never showed up — don't claim a buy
        rm.open_positions += 1
        self.labels[_norm(symbol)] = label
        return f"{plan['qty']:.4f} {symbol} [{label}]"
