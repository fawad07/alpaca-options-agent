"""
instruments/base.py — the InstrumentHandler interface (v2, step 3).

Both asset classes implement this small contract so agent.py can drive options or
crypto without caring which. Per-run flow the agent uses:
    positions = handler.get_positions(session)
    exits     = handler.manage_exits(session, positions, rm)
    for each symbol with an actionable signal:
        label = handler.scan_and_enter(session, symbol, signal, price, rm)  # str if opened, else None
"""
from __future__ import annotations
import asyncio
from mcp_client import submit_close, wait_filled, _norm

FILL_WAIT = 30.0        # seconds to wait for a sale or an option buy to fill


class InstrumentHandler:
    asset_class: str = "base"

    def __init__(self):
        self.problems: list = []       # what the owner must be told, for the journal and Discord
        self.vanished: list = []       # held when the run started, then gone without this run selling it

    def warn(self, text: str) -> None:
        self.problems.append(f"⚠️ {text}")
        print(f"  {self.problems[-1]}")

    async def is_gone(self, session, symbol, looks: int = 3) -> bool:
        """Has this position left the account? Alpaca's list can lag, so look a few times."""
        for _ in range(looks):
            await asyncio.sleep(2)
            try:
                if _norm(symbol) not in [_norm(p.get('symbol')) for p in await self.get_positions(session)]:
                    return True
            except Exception:
                pass                                    # can't tell: assume it is still held
        return False

    async def left(self, session, symbol, rm) -> bool:
        """True if something else (a stop, usually) sold it while this run was busy with it."""
        if not await self.is_gone(session, symbol):
            return False
        self.vanished.append(symbol)
        rm.open_positions -= 1
        return True

    async def sell(self, session, symbol, rm) -> bool:
        """Sell the whole position and wait for the fill: an accepted order is not a sale yet. If it didn't
        fill, say so and return False."""
        try:
            await wait_filled(session, await submit_close(session, symbol), timeout=FILL_WAIT)
            rm.open_positions -= 1
            return True
        except Exception as e:
            if getattr(e, 'maybe_sent', True):
                if await self.is_gone(session, symbol):     # our sale did go through
                    rm.open_positions -= 1
                    return True
            elif await self.left(session, symbol, rm):
                return False
            what = 'sale sent but NOT confirmed' if getattr(e, 'maybe_sent', True) else 'NOT sold'
            self.warn(f"{symbol} {what}: {str(e)[:160]}")
            return False

    def wants(self, sig) -> bool:
        """Is this signal tradable by this asset class? (Options: bull/bear; crypto: bull only.)"""
        return sig.get('direction') in ('bull', 'bear')

    def dry_candidate(self, symbol, sig, price, rm) -> dict:
        """Session-free viability + label for DRY_RUN. Returns {'ok': bool, 'label'/'note': str}."""
        raise NotImplementedError

    async def get_positions(self, session) -> list:
        raise NotImplementedError

    async def manage_exits(self, session, positions, rm) -> int:
        """Close winners/losers; return how many were closed."""
        raise NotImplementedError

    async def scan_and_enter(self, session, symbol, sig, price, rm):
        """Maybe open a position. Return a short label (e.g. '2x SPY call') if opened,
        else None (having printed the block reason)."""
        raise NotImplementedError
