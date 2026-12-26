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
import signals as S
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


def market_open() -> bool:
    """US equity/options market hours (ET). Crypto ignores this — it trades 24/7."""
    from zoneinfo import ZoneInfo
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


def _ranked_signals(handlers, ordering='confidence'):
    """Gather actionable, handler-supported signals across the given asset classes.
    ordering='confidence' → strongest-first (options + crypto compete for the shared cap).
    ordering='universe'   → keep watchlist/list order (V1 behavior — account A).
    Session-free (signals use daily bars). Returns (ranked, skipped)."""
    ranked, skipped = [], []
    for h, uni, ac in handlers:
        for sym in uni:
            df = D.fetch_bars(sym, ac)
            if df.empty:
                skipped.append((sym, ac, 'no data')); continue
            sig = S.signal(df); price = float(df['close'].iloc[-1])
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


# ─────────────────────────── DRY RUN ───────────────────────────
def run_dry():
    from accounts import current_account
    acct = current_account()
    print(f"\n=== Agent run @ {datetime.now():%Y-%m-%d %H:%M}  [DRY_RUN · account {acct.name}] ===")
    equity = C.ACCOUNT_START
    rm = RiskManager(equity=equity, day_start_equity=equity, open_positions=0,
                     max_concurrent=acct.max_concurrent)
    print(f"  Equity ${equity:,.0f} | cap {acct.max_concurrent} | assets {'+'.join(acct.asset_classes)}"
          f" | risk/trade ${rm.max_spend():,.0f}")
    ranked, skipped = _ranked_signals(_handlers(acct), acct.ordering)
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
    if skipped:
        print(f"  ({len(skipped)} not actionable: " +
              ", ".join(f"{s}" for s, _, _ in skipped[:14]) + ")")


# ────────────────────────── LIVE PAPER (via MCP) ───────────────
async def run_live(account=None) -> dict:
    from mcp_client import mcp_session, account as acct_info, _norm
    from accounts import current_account
    acct_cfg = account or current_account()
    handlers = _handlers(acct_cfg)
    print(f"\n=== Agent run @ {datetime.now():%Y-%m-%d %H:%M}  [LIVE_PAPER · account {acct_cfg.name}] ===")
    placed, exits_n = [], 0
    async with mcp_session(acct_cfg) as s:
        info = await acct_info(s)
        equity = float(info.get('equity', C.ACCOUNT_START))
        # Size off WORKING equity (actual − anything withdrawn via the cash-out tool) so
        # money you've taken out is never re-traded. Invisible until a withdrawal is
        # recorded: with withdrawn = 0, working == equity, so A and un-withdrawn B are
        # byte-identical to before. See capital.py / docs/DESIGN_cashout.md.
        import capital
        working = capital.working_equity(acct_cfg.name, equity)
        # starting open positions across all asset classes → one global count
        pos_by_h = [await h.get_positions(s) for h, _, _ in handlers]
        open0 = sum(len(p) for p in pos_by_h)
        rm = RiskManager(equity=working, day_start_equity=working, open_positions=open0,
                         max_concurrent=acct_cfg.max_concurrent)
        print(f"  Equity ${equity:,.0f} | open {open0}/{acct_cfg.max_concurrent} | "
              f"assets {'+'.join(acct_cfg.asset_classes)} | risk/trade ${rm.max_spend():,.0f}")

        mkt = market_open()

        # 0) Liquidate any holdings OUTSIDE this account's current mandate — e.g. legacy
        # options still held after B switched to crypto-only. Self-healing: options only close
        # in market hours, so while the market is shut this is a no-op that retries next run
        # until flat. The agent trades only its mandate but never leaves a holding unmanaged.
        if 'option' not in set(acct_cfg.asset_classes) and mkt:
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

        held_syms = {_norm(p.get('symbol')) for pos in pos_by_h for p in pos}
        # 1) manage exits — options only during market hours; crypto anytime
        for (h, _, ac), pos in zip(handlers, pos_by_h):
            if ac == 'option' and not mkt:
                continue
            exits_n += await h.manage_exits(s, pos, rm)

        # 2) ranked entries — options gated to market hours; crypto 24/7;
        #    skip any symbol we already hold (one position per symbol — no pyramiding)
        ranked, _ = _ranked_signals(handlers, acct_cfg.ordering)
        if not mkt:
            ranked = [c for c in ranked if c[2] != 'option']
        signals_n = len(ranked)
        for conf, h, ac, sym, sig, price in ranked:
            ok, _ = rm.can_open_new()
            if not ok:
                break
            if _norm(sym) in held_syms:
                continue
            label = await h.scan_and_enter(s, sym, sig, price, rm)
            if label:
                placed.append(label)
                held_syms.add(_norm(sym))

        # ── harvest tax ledger: mirror the crypto book into the lot / disposal (Form 8949)
        # trail so EVERY buy and sell — including a broker stop_limit that filled between runs
        # — is tax-logged (the diff of held-vs-booked catches both). Ledger-only: writes CSVs,
        # never a trade or a dollar. Crypto accounts only → Account A is untouched. Wrapped in
        # try/except so a ledger hiccup can never break a trading run. See ledger.py / DESIGN_harvest.md.
        if C.HARVEST_LEDGER and 'crypto' in acct_cfg.asset_classes:
            try:
                import ledger as LG
                cpos, cuni = [], []
                for hh, uni, ac in handlers:
                    if ac == 'crypto':
                        cpos, cuni = await hh.get_positions(s), uni
                holdings, price_lookup = [], {}
                for p in cpos:
                    a = _norm(p.get('symbol'))
                    qty = float(p.get('qty') or 0)
                    holdings.append({'asset': a, 'qty': qty,
                                     'entry': float(p.get('avg_entry_price') or 0)})
                    try:
                        cur = float(p.get('current_price') or 0)
                        if cur <= 0 and qty:
                            cur = float(p.get('market_value') or 0) / qty
                        if cur > 0:
                            price_lookup[a] = cur
                    except Exception:
                        pass
                held_assets = {h2['asset'] for h2 in holdings}
                for lot in LG.open_lots(acct_cfg.name):   # a vanished (sold) lot needs an exit price
                    a = lot['asset']
                    if a in price_lookup or a in held_assets:
                        continue
                    sym2 = next((u for u in cuni if _norm(u) == a), None)
                    if sym2:
                        df2 = D.fetch_bars(sym2, 'crypto')
                        if not df2.empty:
                            price_lookup[a] = float(df2['close'].iloc[-1])
                res = LG.reconcile(acct_cfg.name, holdings, price_lookup)
                if res['buys'] or res['sells']:
                    print(f"  harvest ledger: {len(res['buys'])} buy-lot(s), "
                          f"{len(res['sells'])} disposal(s) booked to the Form 8949 trail")
            except Exception as e:
                print(f"  harvest ledger skipped: {type(e).__name__}: {e}")

    # ── regime-switcher observation layer (opt-in: REGIME_ENABLE; default OFF) ──
    # Fully decoupled from the trade path above (free daily bars, no MCP session), so it
    # can never break trading. It DECIDES the fitting strategy per symbol, LOGS every
    # decision to logs/regime-<acct>.jsonl, and pings Discord only when a regime FLIPS.
    # Momentum stays the sole live executor; the other strategies are announced + logged
    # but execution-gated (config.REGIME_EXEC) until each is independently backtested.
    regime_note = ''
    if C.REGIME_ENABLE and 'crypto' in acct_cfg.asset_classes:
        try:
            import regime as RG
            traded = {_norm(p.split()[-1]) for p in placed}      # symbols opened this run
            changes, tags = [], []
            for sym in acct_cfg.crypto_universe:
                df = D.fetch_bars(sym, 'crypto')
                dec = RG.classify(df, sym)
                changed, prev = RG.detect_change(acct_cfg.name, dec)
                RG.log_decision(acct_cfg.name, dec, changed=changed, prev=prev,
                                mode=C.MODE, acted=_norm(sym) in traded)
                tags.append(f"{sym.split('/')[0]}={dec.regime}/{dec.strategy}")
                if changed:
                    changes.append((dec, prev))
            regime_note = " | regime: " + ", ".join(tags)
            if changes:
                import notify
                lines = [f"🧭 **Risk Gate · Account {acct_cfg.name}** — regime change"]
                lines += [RG.discord_line(dec, prev) for dec, prev in changes]
                notify.send("\n".join(lines))
        except Exception as e:
            print(f"  regime layer skipped: {type(e).__name__}: {e}")

    # build the one-line journal summary of this pass
    parts = []
    if placed:
        parts.append("BOUGHT " + "; ".join(placed))
    if exits_n:
        parts.append(f"closed {exits_n} position(s)")
    if not placed:
        if signals_n == 0:
            parts.append("no signal — nothing actionable across options + crypto")
        else:
            parts.append(f"{signals_n} signal(s) ranked but none opened (cap full / risk gate / no contract)")

    # tell the user on Discord when the agent actually acted (bought / closed).
    # no-op if DISCORD_WEBHOOK_URL isn't set, so this never breaks a run.
    if placed or exits_n:
        import notify
        pct = (equity - C.ACCOUNT_START) / C.ACCOUNT_START * 100 if C.ACCOUNT_START else 0
        m = [f"🛡️ **Risk Gate · Account {acct_cfg.name}** ({'+'.join(acct_cfg.asset_classes)})"]
        if placed:
            m.append("🟢 Bought: " + "; ".join(placed))
        if exits_n:
            m.append(f"🔴 Closed: {exits_n} position(s)")
        m.append(f"📊 Equity ${equity:,.0f} · {pct:+.2f}% · "
                 f"{rm.open_positions}/{acct_cfg.max_concurrent} slots held")
        notify.send("\n".join(m))

    return {'account': acct_cfg.name, 'assets': "+".join(acct_cfg.asset_classes),
            'equity': round(equity, 2), 'open_positions': rm.open_positions,
            'new_trades': len(placed), 'exits': exits_n,
            'summary': "; ".join(parts) + regime_note}


def run_once() -> dict:
    if C.MODE == 'LIVE_PAPER':
        return asyncio.run(run_live())
    run_dry()
    return {'account': deployment_name(), 'assets': deployment_assets(),
            'summary': 'dry run (no live account)'}


if __name__ == '__main__':
    loop_secs = None
    if '--loop' in sys.argv:
        try:
            loop_secs = int(sys.argv[sys.argv.index('--loop') + 1])
        except Exception:
            loop_secs = 900
    if loop_secs:
        print(f"Looping every {loop_secs}s — Ctrl-C to stop.")
        while True:
            run_once()
            time.sleep(loop_secs)
    else:
        run_once()
