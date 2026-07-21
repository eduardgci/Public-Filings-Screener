"""Reconciliation harness (methodology.md WP-3 item 5 — the maintainer's DoD).

    python3 -m src.metrics.reconcile --tickers FIZZ,SMPL,HAIN,DEMO,CALM

Prints each computed TTM figure WITH its provenance (us-gaap tag(s),
accession number(s), period end, stitch method) next to a blank line for the
maintainer to hand-enter the value read off the actual filing. This tool does
NOT fetch the filing text and does NOT fill the "filed value" column — the
reconciliation is the maintainer's manual step by design (the whole point of the DoD
is a human eyeball on the numbers, not a self-graded check). Names with no
cached companyfacts print a clear "fetch live" marker instead of fabricating
anything.

Offline: reads cached companyfacts + the frozen price store. On the laptop,
pass --live to fetch any missing companyfacts through the EDGAR client.
"""

from __future__ import annotations

import argparse
from datetime import date

from src.metrics.library import build_bundle, compute_all, MarketInput
from src.metrics.loaders import (
    load_companyfacts, load_price_store, load_universe,
)
from src.fundamentals.ttm import extract_shares_outstanding


def _fmt(v, nd=2):
    if v is None:
        return "—"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:,.{nd}f}"


def _line(label, res, unit=""):
    """One provenance line + a blank 'FILED VALUE: ____' for hand entry."""
    tag = res.concept or "—"
    accns = ", ".join(res.accns) if res.accns else "—"
    end = res.period_end or "—"
    method = res.method or "—"
    computed = _fmt(res.value) if res.value is not None else f"NULL ({res.note})"
    out = [
        f"  {label:<22} computed: {computed} {unit}",
        f"  {'':<22} tag={tag}  period_end={end}  method={method}",
        f"  {'':<22} accession(s): {accns}",
        f"  {'':<22} FILED VALUE (hand-enter from filing): ______________   match? [ ]",
        "",
    ]
    return "\n".join(out)


def reconcile_ticker(ticker: str, cache_dir: str, price_store: dict, uni_by_ticker: dict,
                     client=None) -> str:
    row = uni_by_ticker.get(ticker.upper())
    if row is None:
        return f"\n### {ticker}\n  NOT in universe.csv survivor set — skipped.\n"
    cik = row["cik"]
    cf = load_companyfacts(cik, cache_dir=cache_dir, client=client)
    header = f"\n### {ticker}  (CIK {cik} — {row.get('name','')})\n"
    if cf is None:
        return (header +
                "  NO cached companyfacts in this environment.\n"
                "  Run with --live on an unrestricted network to fetch, then reconcile.\n")

    b = build_bundle(cf)
    px = price_store.get(ticker.upper(), {})
    mcap = float(row["market_cap"]) if row.get("market_cap") else None
    m = MarketInput(ticker=ticker.upper(), cik=cik,
                    tier="evaluated" if mcap else "rescue", market_cap=mcap,
                    price=px.get("close"), price_as_of=px.get("as_of"),
                    price_source=px.get("source"))

    parts = [header, "  --- TTM line items (verify each against the 10-K/10-Q) ---", ""]
    parts.append(_line("TTM revenue", b.revenue, "USD"))
    parts.append(_line("TTM gross profit", b.gross_profit, "USD"))
    parts.append(_line("TTM net income", b.net_income, "USD"))
    parts.append(_line("TTM diluted EPS", b.diluted_eps, "USD/sh"))
    parts.append(_line("TTM CFO", b.cfo, "USD"))
    parts.append(_line("TTM capex", b.capex, "USD"))
    parts.append(_line("TTM operating income", b.operating_income, "USD"))
    parts.append(_line("TTM D&A", b.depr_amort, "USD"))
    parts.append(_line("TTM interest expense", b.interest_expense, "USD"))

    # instants
    parts.append("  --- balance-sheet inputs (most recent period) ---\n")
    for iv, lbl in [(b.debt_lt_noncurrent, "LT debt noncurrent"),
                    (b.debt_lt_current, "LT debt current"),
                    (b.debt_shortterm, "short-term borrowings"),
                    (b.cash, "cash & equivalents"),
                    (b.equity, "stockholders equity")]:
        computed = _fmt(iv.value) if iv.value is not None else f"NULL ({iv.note})"
        parts.append(f"  {lbl:<22} computed: {computed} USD   tag={iv.concept or '—'} "
                     f"@ {iv.period_end or '—'}  accn={iv.accn or '—'}")
        parts.append(f"  {'':<22} FILED VALUE: ______________   match? [ ]\n")

    # rescue-set shares (if applicable)
    if mcap is None:
        sh = extract_shares_outstanding(cf)
        parts.append("  --- RESCUE-set share count (dei cover page) ---\n")
        parts.append(f"  {'shares outstanding':<22} computed: {_fmt(sh.shares,0)} "
                     f"(multi_class={sh.is_multi_class}, classes={sh.class_count}) "
                     f"@ {sh.as_of or '—'}  accn={sh.accn or '—'}")
        if sh.note:
            parts.append(f"  {'':<22} note: {sh.note}")
        parts.append(f"  {'':<22} FILED VALUE: ______________   match? [ ]\n")

    # computed metrics summary (for cross-check, not hand-entry)
    ms = compute_all(cf, m)
    parts.append("  --- computed metrics (cross-check only) ---\n")
    if not ms.core_ok:
        parts.append(f"  core inputs unresolvable: {ms.note}\n")
    else:
        for name, met in ms.metrics.items():
            v = _fmt(met.value, 4) if met.value is not None else f"NULL ({met.note})"
            parts.append(f"  {name:<22} {v}")
        # D5 amendment (2026-07-08): the gate-facing figure is trailing_pe_mcap
        # (market_cap / TTM net income); trailing_pe (price / EPS) is the
        # retained cross-check. Both already print above via ms.metrics, but
        # called out explicitly here since D5-b was decided precisely because
        # they can diverge under buybacks (SMPL case).
        pe_eps = ms.metrics.get("trailing_pe")
        pe_mcap = ms.metrics.get("trailing_pe_mcap")
        if pe_eps is not None and pe_mcap is not None:
            eps_v = _fmt(pe_eps.value, 4) if pe_eps.value is not None else f"NULL ({pe_eps.note})"
            mcap_v = _fmt(pe_mcap.value, 4) if pe_mcap.value is not None else f"NULL ({pe_mcap.note})"
            parts.append(f"  D5 P/E cross-check: trailing_pe (EPS-based) = {eps_v}  "
                         f"vs  trailing_pe_mcap (gate-facing, D5 amendment) = {mcap_v}")
        parts.append("")
    return "\n".join(parts)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Print computed TTM figures + provenance for hand reconciliation.")
    ap.add_argument("--tickers", required=True, help="comma-separated, e.g. FIZZ,SMPL,HAIN,DEMO,CALM")
    ap.add_argument("--cache-dir", default="data/raw")
    ap.add_argument("--universe", default="data/processed/universe.csv")
    ap.add_argument("--live", action="store_true",
                    help="fetch missing companyfacts via EDGAR (laptop/unrestricted network only)")
    args = ap.parse_args(argv)

    price_store = load_price_store(args.cache_dir)
    uni = {r["ticker"].upper(): r for r in load_universe(args.universe, only_survivors=False)}

    client = None
    if args.live:
        from src.config import get_edgar_user_agent
        from src.fundamentals.edgar_client import EdgarClient
        client = EdgarClient(user_agent=get_edgar_user_agent(), cache_dir=args.cache_dir)

    tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    print("=" * 78)
    print("RECONCILIATION HARNESS — computed vs. filed (hand-verify each FILED VALUE)")
    print("This tool never fills the filed value. Reconciliation is the maintainer's step.")
    print("=" * 78)
    for t in tickers:
        print(reconcile_ticker(t, args.cache_dir, price_store, uni, client=client))


if __name__ == "__main__":
    main()
