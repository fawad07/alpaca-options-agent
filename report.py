"""
report.py — the year-end tax report builder (Account C plan, Decision 4).

Reads the disposal ledger (ledger.py) and produces the "clean sheet for a tax pro":
a Form 8949-aligned CSV (short-term = Part I, long-term = Part II), a Schedule D-style
summary (short / long / net), and an ESTIMATED tax total (federal + state shown separately).

Honesty rails:
  • ESTIMATE only — never tax advice. The owner / their CPA files the real return.
  • FIFO, per-account basis (the IRS default absent specific-ID), as recorded by the logger.
  • Wash-sale is OFF (not applicable to crypto under current law) — stated on the report.
  • Designed to RECONCILE against Alpaca's Form 1099-DA (proceeds 2025+, basis 2026+): the
    bot's records are the source of truth for any basis the 1099-DA leaves blank.
  • Rows flagged BASIS UNKNOWN (coins with no purchase on record) are surfaced loudly so the
    missing cost basis is supplied before filing, never silently treated as $0.

The CLI first refreshes the ledger from Alpaca's own records (fills.py). Writes a CSV
deliverable; moves no money.

Design: docs/DESIGN_harvest.md  (Decision 4)
"""
from __future__ import annotations
import os, csv, datetime as dt
import config as C
import ledger as LG

_DIR = os.path.dirname(__file__)


def _f(x) -> float:
    try:
        return float(x or 0)
    except Exception:
        return 0.0


def build(name: str, year: int | None = None, notes: list | None = None) -> dict:
    """Assemble the report structure for `name`/`year` from the disposal ledger. `notes` =
    known gaps (from fills.notes) that must travel with the numbers."""
    year = year or dt.datetime.now(LG._ET).year
    rows = LG.disposals(name, year)
    short = [r for r in rows if r.get('term') == 'short']
    long = [r for r in rows if r.get('term') == 'long']

    def _sub(group):
        return {
            'count': len(group),
            'proceeds': round(sum(_f(r['proceeds']) for r in group), 2),
            'cost_basis': round(sum(_f(r['cost_basis']) for r in group), 2),
            'gain_loss': round(sum(_f(r['gain_loss']) for r in group), 2),
            'fed_tax': round(sum(_f(r['fed_tax']) for r in group), 2),
            'state_tax': round(sum(_f(r['state_tax']) for r in group), 2),
        }

    s_sub, l_sub = _sub(short), _sub(long)
    net_gain = round(s_sub['gain_loss'] + l_sub['gain_loss'], 2)
    tax = LG.tax_summary(name, year)          # netted, non-negative estimate of tax owed
    unknown = [r for r in rows if 'BASIS UNKNOWN' in str(r.get('note', ''))]

    return {
        'account': name, 'year': year, 'generated': dt.datetime.now(LG._ET).strftime('%Y-%m-%d %H:%M ET'),
        'short': short, 'long': long, 'short_subtotal': s_sub, 'long_subtotal': l_sub,
        'net_gain': net_gain, 'tax': tax, 'rates': LG.tax_rates(),
        'unknown_basis_rows': unknown, 'total_disposals': len(rows),
        'notes': notes or [],
    }


# ── Form 8949 CSV columns (owner/CPA hands this to filing) ───────────────────────
_HDR = ['Part', 'Description of property', 'Date acquired', 'Date sold or disposed',
        'Proceeds', 'Cost basis', 'Gain or (loss)', 'Term', 'Kind (bot)',
        'Est. tax (HELPER — not part of Form 8949)', 'Alpaca order ID', 'Note']


def _desc(r: dict) -> str:
    q = _f(r.get('qty'))
    return f"{f'{q:.9f}'.rstrip('0').rstrip('.')} {r.get('asset', '')}".strip()


def _row(part: str, r: dict) -> list:
    return [part, _desc(r), r.get('acquired', ''), r.get('sold', ''),
            f"{_f(r['proceeds']):.2f}", f"{_f(r['cost_basis']):.2f}", f"{_f(r['gain_loss']):.2f}",
            r.get('term', ''), r.get('kind', ''), f"{_f(r['est_tax']):.2f}",
            r.get('order_id', ''), r.get('note', '')]


def report_path(name: str, year: int) -> str:
    return os.path.join(_DIR, f'form8949-{name}-{year}.csv')


def write_csv(name: str, year: int | None = None, path: str | None = None,
              notes: list | None = None) -> str:
    """Write the Form 8949 CSV (per-disposal rows, Part I short then Part II long) followed by
    a clearly separated Schedule D summary. Returns the file path."""
    rep = build(name, year, notes)
    year = rep['year']
    path = path or report_path(name, year)
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow([f"Risk Gate — Form 8949 / Schedule D (ESTIMATE, not tax advice) · "
                    f"account {name} · tax year {year} · generated {rep['generated']}"])
        w.writerow(['FIFO per-account basis · wash-sale OFF (N/A to crypto) · '
                    'reconcile against Alpaca Form 1099-DA · confirm with a tax pro'])
        w.writerow([])
        w.writerow(_HDR)
        for r in rep['short']:
            w.writerow(_row('I (short-term)', r))
        for r in rep['long']:
            w.writerow(_row('II (long-term)', r))
        # Schedule D summary
        s, l = rep['short_subtotal'], rep['long_subtotal']
        w.writerow([])
        w.writerow(['SCHEDULE D SUMMARY'])
        w.writerow(['', 'Section', 'Disposals', 'Proceeds', 'Cost basis', 'Gain or (loss)',
                    '', '', 'Est. fed tax', 'Est. state tax'])
        w.writerow(['', 'Short-term (Part I)', s['count'], f"{s['proceeds']:.2f}",
                    f"{s['cost_basis']:.2f}", f"{s['gain_loss']:.2f}", '', '',
                    f"{s['fed_tax']:.2f}", f"{s['state_tax']:.2f}"])
        w.writerow(['', 'Long-term (Part II)', l['count'], f"{l['proceeds']:.2f}",
                    f"{l['cost_basis']:.2f}", f"{l['gain_loss']:.2f}", '', '',
                    f"{l['fed_tax']:.2f}", f"{l['state_tax']:.2f}"])
        w.writerow(['', 'NET capital gain/(loss)', rep['total_disposals'], '', '',
                    f"{rep['net_gain']:.2f}"])
        w.writerow([])
        t = rep['tax']
        w.writerow(['ESTIMATED TAX OWED (netted within term, non-negative):',
                    f"${t['est_tax_owed']:.2f}"])
        w.writerow([f"  rates: short {rep['rates']['short_combined']:.0%} "
                    f"(fed {rep['rates']['fed_short']:.0%} + state {rep['rates']['state']:.0%}), "
                    f"long {rep['rates']['long_combined']:.0%}"])
        if rep['unknown_basis_rows']:
            w.writerow([])
            w.writerow([f"⚠ {len(rep['unknown_basis_rows'])} disposal(s) have UNKNOWN cost basis "
                        f"(no purchase on record) — supply the missing basis before filing."])
        for n in rep['notes']:
            w.writerow([f"⚠ {n}"])
    return path


def render(rep: dict) -> str:
    s, l, t = rep['short_subtotal'], rep['long_subtotal'], rep['tax']
    L = [f"  tax year {rep['year']} · {rep['total_disposals']} disposal(s) · generated {rep['generated']}"]
    L.append(f"  Short-term (Part I):  {s['count']:>3} · proceeds ${s['proceeds']:,.2f} · "
             f"cost ${s['cost_basis']:,.2f} · gain/(loss) ${s['gain_loss']:,.2f}")
    L.append(f"  Long-term  (Part II): {l['count']:>3} · proceeds ${l['proceeds']:,.2f} · "
             f"cost ${l['cost_basis']:,.2f} · gain/(loss) ${l['gain_loss']:,.2f}")
    L.append(f"  → NET capital gain/(loss): ${rep['net_gain']:,.2f}")
    L.append(f"  → ESTIMATED tax owed: ${t['est_tax_owed']:,.2f}  "
             f"(short {rep['rates']['short_combined']:.0%}, long {rep['rates']['long_combined']:.0%})")
    if rep['unknown_basis_rows']:
        L.append(f"  ⚠ {len(rep['unknown_basis_rows'])} disposal(s) have UNKNOWN basis — supply before filing.")
    L += [f"  ⚠ {n}" for n in rep['notes']]
    L.append("  (ESTIMATE only — FIFO per-account, wash-sale off; reconcile vs Form 1099-DA; not tax advice.)")
    return "\n".join(L)


# ── CLI: python report.py B [year]  → prints summary + writes the CSV ────────────
def main() -> None:
    import asyncio, sys
    import fills
    from accounts import get_account
    acct = get_account(sys.argv[1] if len(sys.argv) > 1 else 'B')
    year = int(sys.argv[2]) if len(sys.argv) > 2 else dt.datetime.now(LG._ET).year
    notes = fills.notes(asyncio.run(fills.sync(acct)), year)
    print(f"\n=== Form 8949 / Schedule D (estimate) · account {acct.name} ===")
    print(render(build(acct.name, year, notes)))
    print(f"  CSV written: {write_csv(acct.name, year, notes=notes)}")


if __name__ == '__main__':
    main()
