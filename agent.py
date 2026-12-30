"""
agent.py — the autonomous options agent (Risk Gate).

Modes (set AGENT_MODE in .env):
  • DRY_RUN     — real data + signals + risk gates, prints the trades it WOULD make.
                  No account or MCP needed. Build/test freely.
  • LIVE_PAPER  — trades your Alpaca PAPER account THROUGH the MCP server:
                  picks an ATM option, applies every risk gate, places the order,
                  and manages exits (take-profit / stop). Paper money only.

Flow per run:
  manage open positions (TP/SL) → for each symbol: data → signal → option → GATES → buy

Run once:   .venv/bin/python agent.py
Loop:       .venv/bin/python agent.py --loop 900      (every 15 min, during market hours)
"""
from __future__ import annotations
import os, sys, json, time, asyncio, datetime as dt
from datetime import datetime
import config as C
import data as D
import journal
import live_gate as LG
import signals as S
import strategies as ST
from risk import RiskManager


def log(event: dict):
    event['ts'] = datetime.now().isoformat(timespec='seconds')
    C.LOG_DIR.mkdir(exist_ok=True)
    with open(C.TRADE_LOG, 'a') as f:
        f.write(json.dumps(event) + '\n')


def _dte(expiration_date: str) -> int:
    return (dt.date.fromisoformat(expiration_date) - dt.date.today()).days


# ── multi-asset orchestration (v2, step 7) ─────────────────────
def deployment_name() -> str:
    from accounts import current_account
    return current_account().name


def deployment_assets() -> str:
    from accounts import current_account
    return "+".join(current_account().asset_classes)


async def market_open(session) -> bool:
    """Is the stock and options market open right now? Alpaca's clock knows holidays and early closes. If it
    can't be read, fall back to weekday and time. Crypto ignores this — it trades 24/7."""
    from mcp_client import call
    from zoneinfo import ZoneInfo
    try:
        is_open = (await call(session, 'get_clock'))['is_open']
        if isinstance(is_open, bool):
            return is_open
        why = f'is_open={is_open!r}'
    except Exception as e:
        why = f'{type(e).__name__}: {str(e)[:120]}'
    print(f"  ⚠️ could not read Alpaca's clock ({why}); using the time of day, which ignores holidays")
    et = datetime.now(ZoneInfo('America/New_York'))
    return et.weekday() < 5 and (et.hour, et.minute) >= (9, 30) and et.hour < 16


def _handlers(account):
    """Asset handlers for THIS account, each with the account's own universe.
    Account A → options only; account B → options + crypto."""
    hs = []
    if 'option' in account.asset_classes:
        from instruments.options import OptionsHandler
        hs.append((OptionsHandler(), list(account.option_universe), 'option'))
    if 'crypto' in account.asset_classes:
        from instruments.crypto import CryptoSpotHandler
        hs.append((CryptoSpotHandler(), list(account.crypto_universe), 'crypto'))
    return hs


NO_DATA = 'no usable price data'


def _no_data(skipped) -> str:
    """'' if every symbol had prices, else a warning naming the ones that could not be checked."""
    syms = [sym for sym, _, why in skipped if why == NO_DATA]
    return f"⚠️ {NO_DATA}: {', '.join(syms)}" if syms else ''


def _ranked_signals(handlers, ordering='confidence'):
    """Gather actionable, handler-supported signals across the given asset classes.
    ordering='confidence' → strongest-first (options + crypto compete for the shared cap).
    ordering='universe'   → keep watchlist/list order (V1 behavior — account A).
    Session-free (signals use daily bars). Returns (ranked, skipped)."""
    ranked, skipped = [], []
    for h, uni, ac in handlers:
        for sym in uni:
            df = D.fetch_bars(sym, ac)
            sig = S.signal(df)
            if sig['reason'] == S.NOT_ENOUGH_DATA:      # download failed, or too few days to judge
                skipped.append((sym, ac, NO_DATA)); continue
            price = float(df['close'].iloc[-1])
            if sig['direction'] == 'neutral' or sig['confidence'] < C.MIN_CONFIDENCE:
                skipped.append((sym, ac, f"no signal ({sig['reason']})")); continue
            if not h.wants(sig):
                skipped.append((sym, ac, f"{sig['direction']} unsupported (long-only)")); continue
            # L1 calibration: rank by cross-asset-comparable percentile (confidence accounts);
            # raw confidence still gates "is it actionable" above. Universe-order keeps raw.
            score = S.calibrated_confidence(df) if ordering == 'confidence' else sig['confidence']
            ranked.append((score, h, ac, sym, sig, price))
    if ordering == 'confidence':
        ranked.sort(key=lambda c: c[0], reverse=True)
    # 'universe' → leave in insertion order (handlers × watchlist order) = V1 behavior
    return ranked, skipped


def _views(acct) -> list:
    """What the completed days say about each coin, for accounts that run more than MOMENTUM."""
    if 'crypto' not in acct.asset_classes or not (len(acct.strategies) > 1 or C.REGIME_ENABLE):
        return []
    out = []
    for pair in acct.crypto_universe:
        try:
            out.append(ST.view(pair))
        except Exception as e:                       # one coin's bad data must not stop the others
            print(f"  {pair}: strategies not checked — {type(e).__name__}: {e}")
            out.append(ST.View(pair))
    return out


def _add_strategies(ranked, handlers, acct, views) -> list:
    """MOMENTUM's candidates first, then the account's other strategies in priority order."""
    if 'MOMENTUM' not in acct.strategies:
        ranked = [c for c in ranked if c[2] != 'crypto']
    crypto = next((h for h, _, ac in handlers if ac == 'crypto'), None)
    more = ST.extra_candidates(views, acct.strategies, {c[3] for c in ranked})
    return ranked + [(0.0, crypto, 'crypto', pair, sig, price) for pair, sig, price in more]


def _announce(acct, views, labels) -> str:
    """Log each coin's market type, ping Discord if it changed, and return 'BTC=CASH, ETH=DIP'."""
    import regime as RG
    tags, changes = [], []
    for v in views:
        coin = v.pair.replace('/', '').upper()
        doing = (labels[coin] or 'MOMENTUM?') if coin in labels else ST.CASH if v.ok else ST.NO_DATA
        tags.append(f"{v.pair.split('/')[0]}={doing}")
        if v.ok:
            changed, prev = RG.detect_change(acct.name, v.pair, v.regime)
            RG.log_decision(acct.name, v.pair, v.regime, prev, doing)
            if changed:
                changes.append(f"`{v.pair}` {prev or 'first check'} → **{v.regime}** · now {doing}")
    if changes:
        import notify
        notify.send("\n".join([f"🧭 **Risk Gate · Account {acct.name}** — market type changed"] + changes))
    return ', '.join(tags)


# ─────────────────────────── DRY RUN ───────────────────────────
def run_dry():
    from accounts import current_account
    acct = current_account()
    print(f"\n=== Agent run @ {datetime.now():%Y-%m-%d %H:%M}  [DRY_RUN · account {acct.name}] ===")
    equity = C.ACCOUNT_START
    rm = RiskManager(equity=equity, day_start_equity=equity, open_positions=0,
                     max_concurrent=acct.max_concurrent)
    if acct.live:
        rm.buy_limit, rm.day_limit = LG.limits()
    print(f"  Equity ${equity:,.0f} | cap {acct.max_concurrent} | assets {'+'.join(acct.asset_classes)}"
          f" | risk/trade ${rm.max_spend():,.0f}")
    handlers = _handlers(acct)
    ranked, skipped = _ranked_signals(handlers, acct.ordering)
    ranked = _add_strategies(ranked, handlers, acct, _views(acct))
    skipped = [x for x in skipped if x[0] not in {c[3] for c in ranked}]
    print(f"  --- {len(ranked)} candidate signal(s) [{acct.ordering}-order], fill up to {acct.max_concurrent} ---")
    filled = 0
    for conf, h, ac, sym, sig, price in ranked:
        if filled >= acct.max_concurrent:
            print(f"  [no slot]  {sym:8} {ac:6} conf {conf:.2f}"); continue
        prev = h.dry_candidate(sym, sig, price, rm)
        if not prev.get('ok'):
            print(f"  [skip]     {sym:8} {ac:6} conf {conf:.2f} — {prev.get('note')}"); continue
        filled += 1
        print(f"  [FILL {filled}/{acct.max_concurrent}] {sym:8} {ac:6} conf {conf:.2f} — {prev['label']}")
    quiet = [s for s, _, why in skipped if why != NO_DATA]
    if quiet:
        print(f"  ({len(quiet)} not actionable: " + ", ".join(quiet[:14]) + ")")
    if _no_data(skipped):
        print(f"  {_no_data(skipped)}")


# ────────────────────────── LIVE PAPER (via MCP) ───────────────
async def run_live(account=None) -> dict:
    from mcp_client import (mcp_session, account as acct_info, bought_today, net_transfers,
                            underlying, is_paused, _norm)
    from accounts import current_account
    acct_cfg = account or current_account()
    if acct_cfg.live and LG.killed():
        print(f"\n🛑 EMERGENCY STOP is on for account {acct_cfg.name}: not connecting, nothing bought or sold.")
        return {'account': acct_cfg.name, 'assets': "+".join(acct_cfg.asset_classes), 'equity': '',
                'open_positions': '', 'new_trades': 0, 'exits': 0,
                'summary': 'EMERGENCY STOP is on: nothing bought or sold; stop orders at Alpaca still work'}
    limits = LG.limits() if acct_cfg.live else None      # read before connecting: a bad value stops the run
    handlers = _handlers(acct_cfg)
    # Asked once, before connecting: it raises if the emergency stop is on, and a stop added during the run must
    # not lose the report of trades already made.
    real_money = LG.use_real_money(acct_cfg)
    mode = 'REAL MONEY' if real_money else 'LIVE_PAPER'
    print(f"\n=== Agent run @ {datetime.now():%Y-%m-%d %H:%M}  [{mode} · account {acct_cfg.name}] ===")
    # problems and notes go in the journal line and the Discord message; only a problem is worth a message of its own
    placed, exits_n, problems, notes = [], 0, [], []
    async with mcp_session(acct_cfg) as s:
        info = await acct_info(s)
        LG.check_account(acct_cfg, info)
        equity = float(info.get('equity', C.ACCOUNT_START))
        # Size off WORKING equity (actual − anything withdrawn via the cash-out tool) so
        # money you've taken out is never re-traded. Invisible until a withdrawal is
        # recorded: with withdrawn = 0, working == equity, so A and un-withdrawn B are
        # byte-identical to before. Real withdrawals have already left the equity. See capital.py.
        import capital
        paper, ret = not real_money, ''
        last_close = float(info.get('last_equity') or 0)
        try:
            working = capital.working_equity(acct_cfg.name, equity, paper)
            day_start = capital.working_equity(acct_cfg.name, last_close, paper) if last_close > 0 else working
            # For Discord. C's percentage waits until its real starting amount is recorded (docs/ACCOUNT_C.md).
            if not acct_cfg.live or capital.recorded(acct_cfg.name):
                ret = f" · {capital.true_return(acct_cfg.name, equity, paper) * 100:+.2f}%"
        except Exception as e:                       # the sell rules below must still run, so stop buys only
            working, day_start = equity, last_close or equity
            problems.append(f"⚠️ no buys: {e}")
            print(f"  {problems[-1]}")
        # starting open positions across all asset classes → one global count
        pos_by_h = [await h.get_positions(s) for h, _, _ in handlers]
        open0 = sum(len(p) for p in pos_by_h)
        # Daily loss stop: compare with Alpaca's equity at the last market close.
        if last_close <= 0:
            print("  ⚠️ daily loss stop not checked — Alpaca gave no equity for the last close")
        rm = RiskManager(equity=working, day_start_equity=day_start, open_positions=open0,
                         max_concurrent=acct_cfg.max_concurrent)
        rm.blocked = problems[-1] if problems else ''
        print(f"  Equity ${equity:,.0f} | open {open0}/{acct_cfg.max_concurrent} | "
              f"assets {'+'.join(acct_cfg.asset_classes)} | risk/trade ${rm.max_spend():,.0f}")

        mkt = await market_open(s)

        # 0) Liquidate any holdings OUTSIDE this account's current mandate — e.g. legacy
        # options still held after B switched to crypto-only. Self-healing: options only close
        # in market hours, so while the market is shut this is a no-op that retries next run
        # until flat. The agent trades only its mandate but never leaves a holding unmanaged.
        if 'option' not in set(acct_cfg.asset_classes) and mkt:
            try:                                      # an error here must not skip the coin sell rules below
                from mcp_client import option_positions as _optpos, close_option as _closeopt
                legacy = await _optpos(s)
                if legacy:
                    print(f"  liquidating {len(legacy)} legacy option position(s) (outside "
                          f"{'+'.join(acct_cfg.asset_classes)} mandate)")
                    for p in legacy:                      # best-effort; off-hours closes are rejected
                        try:
                            await _closeopt(s, p.get('symbol'))
                        except Exception:
                            pass
                    await asyncio.sleep(2)
                    remaining = {_norm(p.get('symbol')) for p in await _optpos(s)}
                    closed = [p for p in legacy if _norm(p.get('symbol')) not in remaining]
                    exits_n += len(closed)               # count ONLY positions that actually closed
                    for p in closed:
                        print(f"    closed {p.get('symbol')}")
                    still = len(legacy) - len(closed)
                    if still:
                        print(f"    {still} option(s) not closed now (market closed?) — retry next run")
            except Exception as e:
                problems.append(f"⚠️ old option clean-up failed: {type(e).__name__}: {str(e)[:120]}")
                print(f"  {problems[-1]}")

        # By stock, not by contract: holding any SPY option counts as holding SPY. Read before the sells, so
        # something sold in this run isn't bought straight back.
        held_syms = {underlying(p.get('symbol')) for pos in pos_by_h for p in pos}
        # 1) manage exits — options only during market hours; crypto anytime
        for (h, _, ac), pos in zip(handlers, pos_by_h):
            if ac == 'option' and not mkt:
                continue
            try:
                exits_n += await h.manage_exits(s, pos, rm)
            except Exception as e:                   # still report what was sold, and buy nothing
                exits_n += len(getattr(h, 'sold', []))
                rm.blocked = 'the sell check failed'
                problems.append(f"⚠️ {ac} sell check failed: {type(e).__name__}: {str(e)[:120]}")
                print(f"  {problems[-1]}")

        # Money put in or taken out since the last close is not a gain or a loss. Read after the sells, so a
        # failure here can't block them.
        if last_close > 0:
            try:
                moved = await net_transfers(s, info.get('balance_asof'))
                if moved:
                    rm.day_start_equity += moved
                    print(f"  daily loss stop: adjusted for ${moved:+,.2f} moved in or out since the last close")
            except Exception as e:
                print(f"  ⚠️ could not read deposits and withdrawals — {type(e).__name__}: {str(e)[:120]}")
                if acct_cfg.live:
                    rm.blocked = 'the daily loss stop could not be checked'

        # Account C only: the dollar limits. Read after the sells, so a failure here can't block them.
        if limits:
            rm.buy_limit, rm.day_limit = limits
            try:
                rm.spent_today = await bought_today(s, rm.buy_limit)
                print(f"  limits: ${rm.buy_limit:,.0f} per buy, ${rm.day_limit:,.0f} per day "
                      f"(${rm.spent_today:,.0f} spent today)")
            except Exception as e:
                rm.spent_today = rm.day_limit
                print(f"  ⚠️ no new buys: could not read today's spending — {str(e)[:160]}")

        # "Stay in cash" flag, set by flatten. It stops buys only. If it can't be read, assume it is on.
        async def pause_reason() -> str:
            try:
                if not await is_paused(s):
                    return ''
                notes.append('PAUSED: staying in cash until you run flatten resume')
                return notes[-1]
            except Exception as e:
                problems.append(f'⚠️ no buys: could not read the pause flag ({str(e)[:80]})')
                return problems[-1]
        paused = await pause_reason()
        if paused:
            rm.blocked = paused

        # 2) ranked entries — options gated to market hours; crypto 24/7;
        #    skip any symbol we already hold (one position per symbol — no pyramiding)
        ranked, skipped = _ranked_signals(handlers, acct_cfg.ordering)
        no_data = _no_data(skipped)
        checked_any = bool(ranked) or any(why != NO_DATA for _, _, why in skipped)
        if no_data:
            print(f"  {no_data}")
        if not mkt:
            ranked = [c for c in ranked if c[2] != 'option']
        views = _views(acct_cfg)
        ranked = _add_strategies(ranked, handlers, acct_cfg, views)
        signals_n = len(ranked)
        for conf, h, ac, sym, sig, price in ranked:
            ok, why = rm.can_open_new()
            if not ok:
                print(f"  no new buys: {why}")
                break
            if _norm(sym) in held_syms:         # one position per symbol
                continue
            paused = await pause_reason()       # again: flatten may have been run since this run started
            if paused:
                print(f"  no new buys: {paused}")
                break
            try:
                label = await h.scan_and_enter(s, sym, sig, price, rm)
            except Exception as e:              # one symbol's error must not lose the others or the report
                problems.append(f"⚠️ {sym}: {type(e).__name__}: {str(e)[:120]}")
                print(f"  {problems[-1]}")
                continue
            if label:
                placed.append(label)
                held_syms.add(_norm(sym))
        labels = {k: v for h, _, _ in handlers for k, v in getattr(h, 'labels', {}).items()}
        sold = [x for h, _, _ in handlers for x in getattr(h, 'sold', [])]
        problems += [x for h, _, _ in handlers for x in getattr(h, 'problems', [])]

        # What Alpaca's stops sold, mostly between runs. Last, so a problem here can't affect a trade.
        stopped = []
        for h, _, ac in handlers:
            if ac == 'crypto':
                try:
                    stopped = await h.stop_sales(s, *journal.last_look(acct_cfg.name))
                except Exception as e:
                    problems.append(f"⚠️ {journal.NOT_CHECKED}: {type(e).__name__}: {str(e)[:120]}")
            for sym in getattr(h, 'vanished', []):
                if _norm(sym) not in [coin for coin, _ in stopped]:
                    problems.append(f"⚠️ {sym} left the account during this run and no stop sale was found: check Alpaca")
        stopped = [text for _, text in stopped]

    # what each coin is doing (its label, or CASH), and a Discord message when its market type changes.
    # Runs after all trading is finished, so a problem here can't affect a trade.
    coin_note = ''
    if views:
        try:
            coin_note = '; coins: ' + _announce(acct_cfg, views, labels)
        except Exception as e:
            print(f"  market notes skipped: {type(e).__name__}: {e}")

    # build the one-line journal summary of this pass
    parts = []
    if placed:
        parts.append("BOUGHT " + "; ".join(placed))
    if sold:
        parts.append("SOLD " + "; ".join(sold))
    if stopped:
        parts.append("STOP SOLD " + "; ".join(stopped))
        print(f"  {parts[-1]}")
    if exits_n > len(sold):
        parts.append(f"closed {exits_n - len(sold)} position(s)")
    if not placed:
        if not mkt and set(acct_cfg.asset_classes) == {'option'}:
            parts.append("market closed — no action")
        elif signals_n == 0 and not checked_any:
            parts.append("nothing could be checked")
        elif signals_n == 0:
            parts.append("no signal — nothing actionable across options + crypto")
        else:
            parts.append(f"{signals_n} signal(s) ranked but none opened (cap full / risk gate / no contract)")
    if no_data:
        parts.append(no_data)
    problems = [' '.join(p.split()).replace('|', '/') for p in problems]      # or the journal table breaks
    parts += problems + notes

    # tell the user on Discord when the agent acted (bought / closed) or something went wrong.
    # no-op if DISCORD_WEBHOOK_URL isn't set, so this never breaks a run.
    if placed or exits_n or stopped or problems:
        import notify
        m = [f"🛡️ **Risk Gate · Account {acct_cfg.name}** ({'+'.join(acct_cfg.asset_classes)})"]
        if placed:
            m.append("🟢 Bought: " + "; ".join(placed))
        if sold:
            m.append("🔴 Sold: " + "; ".join(sold))
        if stopped:
            m.append("🛑 Sold by its stop at Alpaca: " + "; ".join(stopped))
        if exits_n > len(sold):
            m.append(f"🔴 Closed: {exits_n - len(sold)} position(s)")
        m += problems + notes
        m.append(f"📊 Equity ${equity:,.0f}{ret} · "
                 f"{rm.open_positions}/{acct_cfg.max_concurrent} slots held")
        notify.send("\n".join(m))

    return {'account': acct_cfg.name, 'assets': "+".join(acct_cfg.asset_classes),
            'equity': round(equity, 2), 'open_positions': rm.open_positions,
            'new_trades': len(placed), 'exits': exits_n + len(stopped), 'market': 'open' if mkt else 'closed',
            'summary': "; ".join(parts) + coin_note}


def run_once() -> dict:
    if C.MODE == 'LIVE_PAPER':
        return asyncio.run(run_live())
    run_dry()
    return {'account': deployment_name(), 'assets': deployment_assets(),
            'summary': 'dry run (no live account)'}


def loop(secs: int) -> None:
    """Run a pass every `secs` seconds. A failed pass is reported and the next one still runs, so the sell
    rules keep being checked."""
    import traceback
    print(f"Looping every {secs}s — Ctrl-C to stop.")
    while True:
        try:
            run_once()
        except Exception as e:
            traceback.print_exc()
            print(f"  ⚠️ this pass failed ({type(e).__name__}: {str(e)[:160]}); trying again in {secs}s")
        time.sleep(secs)


if __name__ == '__main__':
    loop_secs = None
    if '--loop' in sys.argv:
        try:
            loop_secs = int(sys.argv[sys.argv.index('--loop') + 1])
        except Exception:
            loop_secs = 900
    if loop_secs:
        loop(loop_secs)
    else:
        run_once()
