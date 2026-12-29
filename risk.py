"""
risk.py — the risk gates. Every intended trade must pass ALL of these before
it can be placed. This is the part judges specifically ask for, and it's the
part that keeps a paper account from blowing up.

Design principle carried over from the whole project: protect the account first.
"""
from __future__ import annotations
import config as C


FILL_CUSHION = 0.02     # with a dollar limit, aim 2% under it: a market order can fill above the last price


class RiskManager:
    # Dollar limits, set only for Account C (agent.py). None = no limit.
    buy_limit: float | None = None
    day_limit: float | None = None
    spent_today: float = 0.0
    blocked: str = ''               # a reason to buy nothing more this run

    def __init__(self, equity: float, day_start_equity: float, open_positions: int,
                 max_concurrent: int | None = None):
        self.equity = equity
        self.day_start_equity = day_start_equity
        self.open_positions = open_positions
        self.max_concurrent = max_concurrent if max_concurrent is not None else C.MAX_CONCURRENT

    # ── portfolio-level gates ────────────────────────────────
    def daily_loss_ok(self) -> tuple[bool, str]:
        if self.day_start_equity <= 0:
            return True, ''
        dd = (self.equity - self.day_start_equity) / self.day_start_equity
        if dd <= -C.DAILY_LOSS_LIMIT_PCT:
            return False, f'daily loss limit hit ({dd:.1%}) — no new trades today'
        return True, ''

    def capacity_ok(self) -> tuple[bool, str]:
        if self.open_positions >= self.max_concurrent:
            return False, f'max {self.max_concurrent} concurrent positions reached'
        return True, ''

    # ── trade-level gates ────────────────────────────────────
    def contract_ok(self, dte: int, is_long: bool) -> tuple[bool, str]:
        if C.DEFINED_RISK_ONLY and not is_long:
            return False, 'defined-risk only: agent buys options, never sells naked'
        if dte < C.MIN_DTE:
            return False, f'expiry too close ({dte}d < {C.MIN_DTE}d)'
        if dte > C.MAX_DTE:
            return False, f'expiry too far ({dte}d > {C.MAX_DTE}d)'
        return True, ''

    def max_spend(self) -> float:
        """Dollar cap for a single option trade (risk % of equity).
        A long option's max loss is its premium, so premium <= this cap
        means the trade risks at most MAX_RISK_PER_TRADE_PCT of the account."""
        return self.equity * C.MAX_RISK_PER_TRADE_PCT

    def size_contracts(self, premium_per_contract: float) -> int:
        """How many contracts fit under the risk cap. (1 contract = 100 shares,
        so cost = premium * 100.)"""
        if premium_per_contract <= 0:
            return 0
        cost_each = premium_per_contract * 100
        return int(self.max_spend() // cost_each)

    def size_crypto(self, price: float, stop_pct: float,
                    max_notional_pct: float) -> tuple[float, float, float]:
        """Crypto spot is NOT defined-risk, so risk = position notional × stop distance.
        notional = min( (2% of equity) / stop%,  max_notional% × equity );  qty = notional/price.
        Returns (qty, notional$, worst_case_loss$). The max-notional cap keeps one coin
        from dominating and usually holds actual risk at or below the 2% cap."""
        if price <= 0 or stop_pct <= 0:
            return 0.0, 0.0, 0.0
        notional = min(self.equity * C.MAX_RISK_PER_TRADE_PCT / stop_pct,
                       self.equity * max_notional_pct)
        if self.buy_limit is not None:
            notional = min(notional, self.buy_limit * (1 - FILL_CUSHION))
        qty = notional / price
        return round(qty, 6), round(notional, 2), round(notional * stop_pct, 2)

    def spend_ok(self, notional: float) -> tuple[bool, str]:
        """Would this buy, filled 2% worse than planned, still fit under today's dollar limit?"""
        need = notional / (1 - FILL_CUSHION)
        if self.day_limit is not None and self.spent_today + need > self.day_limit + 0.01:
            return False, f'daily limit: ${self.spent_today:,.0f} of ${self.day_limit:,.0f} already spent today'
        return True, ''

    def count_buy(self, notional: float) -> None:
        self.spent_today += notional / (1 - FILL_CUSHION)

    # ── one call that checks the portfolio gates ─────────────
    def can_open_new(self) -> tuple[bool, str]:
        for ok, why in ((not self.blocked, self.blocked), self.daily_loss_ok(), self.capacity_ok()):
            if not ok:
                return False, why
        return True, ''
