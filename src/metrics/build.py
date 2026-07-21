"""Build the metrics table + per-name data-quality reports.

    python3 -m src.metrics.build [--live] [--limit N] [--tickers A,B,C]

Reads the universe.csv survivor set (excluded==False), loads each name's
companyfacts (cache-first; --live fetches missing ones via the EDGAR client on
a machine with live network access), computes every D-register metric with provenance,
and writes:

  data/processed/metrics.csv     one row per name, one column per metric +
                                 provenance columns (tags / accessions /
                                 period end) + tier + rescue admission status
  output/dq/<TICKER>.md          per-name data-quality report
  output/metrics_run_summary.txt coverage counts, both tiers, rescue outcome

Two tiers (never silently dropped):
  * evaluated  — market_cap already known (universe.csv).
  * rescue     — market_cap null (shares missing from XBRL frames). We extract
                 dei:EntityCommonStockSharesOutstanding from companyfacts (sum
                 share classes), price it from the frozen price store, apply
                 the D1 cap band from config (universe membership, NOT a screen
                 gate), and either admit it or record exactly why not.

DIVISION OF LABOR: no gate/score/judgement here beyond finishing D1 universe
membership for the rescue tier. Everything undefined is recorded with a reason.
"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import date
from pathlib import Path
from typing import Optional

from src.config import load_thresholds
from src.metrics.dq import build_dq, render_markdown
from src.metrics.library import compute_all, MarketInput, Metric
from src.metrics.loaders import load_companyfacts, load_price_store, load_universe
from src.fundamentals.ttm import extract_shares_outstanding

METRIC_ORDER = [
    "trailing_pe", "trailing_pe_mcap", "enterprise_value", "ev_ebit", "ev_fcf", "fcf_yield",
    "fcf_conversion", "net_debt_ebitda", "interest_coverage", "roic",
    "gross_margin_ttm", "gm_stddev_5y",
    "revenue_growth_ttm_yoy", "revenue_growth_fy_yoy",  # 2026-07-20: Phase-3 top-10 table
]


def _band(thresholds: dict) -> tuple[float, float]:
    mc = thresholds["market_cap"]
    return float(mc["floor_usd"]), float(mc["ceiling_usd"])


def rescue_market_cap(companyfacts: dict, price: Optional[float], floor: float, ceiling: float):
    """Compute a rescue-tier market cap from dei shares x price and apply the
    D1 band. Returns (market_cap, shares_result, admitted, reason)."""
    sh = extract_shares_outstanding(companyfacts)
    if sh.shares is None:
        return None, sh, False, f"rescue failed: {sh.note}"
    if price is None:
        return None, sh, False, "rescue failed: no price in frozen price store"
    mcap = sh.shares * price
    if floor <= mcap <= ceiling:
        return mcap, sh, True, f"rescued: dei shares x price = {mcap:,.0f} within D1 band"
    return mcap, sh, False, (f"rescue computed mcap {mcap:,.0f} outside D1 band "
                             f"[{floor:,.0f}, {ceiling:,.0f}] — not admitted (universe rule, not a screen gate)")


def _prov_cell(met: Metric) -> tuple[str, str, str]:
    tags = "|".join(met.provenance.tags)
    accns = "|".join(met.provenance.accns)
    end = str(met.provenance.period_end) if met.provenance.period_end else ""
    return tags, accns, end


def build_row(ticker: str, cik: str, tier: str, ms, rescue_status: str = "") -> dict:
    row = {"ticker": ticker, "cik": cik, "tier": tier, "rescue_status": rescue_status,
           "core_ok": ms.core_ok, "core_missing": "|".join(ms.core_missing),
           "reason": ms.note or ""}
    for name in METRIC_ORDER:
        met = ms.metrics.get(name) if ms.metrics else None
        if met is None:
            row[name] = ""
            row[f"{name}__note"] = "not computed (core inputs missing)" if not ms.core_ok else ""
            row[f"{name}__tags"] = ""
            row[f"{name}__accns"] = ""
            row[f"{name}__period_end"] = ""
        else:
            row[name] = "" if met.value is None else repr(met.value)
            row[f"{name}__note"] = met.note or ("; ".join(met.flags) if met.flags else "")
            t, a, e = _prov_cell(met)
            row[f"{name}__tags"] = t
            row[f"{name}__accns"] = a
            row[f"{name}__period_end"] = e
    return row


def csv_fieldnames() -> list[str]:
    base = ["ticker", "cik", "tier", "rescue_status", "core_ok", "core_missing", "reason"]
    for name in METRIC_ORDER:
        base += [name, f"{name}__note", f"{name}__tags", f"{name}__accns", f"{name}__period_end"]
    return base


def _summarize(rows: list[dict]) -> dict:
    """Derive run counts from the finished rows.

    Deliberately computed from the output rather than tallied during the
    loop: with --resume the loop only sees part of the file, so a counter
    would under-report. Reading the rows back gives the same numbers whether
    the run happened in one pass or five.

    Rows may come from a CSV (all values strings) or straight from
    `build_row` (native types), so booleans are compared loosely.
    """
    def truthy(v) -> bool:
        return str(v).strip().lower() == "true" if not isinstance(v, bool) else v

    stats = {"evaluated": 0, "rescue_admitted": 0, "rescue_not_admitted": 0,
             "no_companyfacts": 0, "core_ok": 0, "core_missing": 0, "total": len(rows)}
    for r in rows:
        reason = str(r.get("reason", "") or "")
        if reason.startswith("companyfacts not available"):
            stats["no_companyfacts"] += 1
            continue
        if str(r.get("tier", "")).strip() == "rescue":
            # `rescue_market_cap` prefixes the admitted case with "rescued:"
            # and every rejection with "rescue failed:" / "rescue computed
            # ... not admitted". Match the admitted prefix specifically
            # rather than searching for the word "admitted", which appears
            # in the rejection text too.
            status = str(r.get("rescue_status", "") or "").strip().lower()
            if status.startswith("rescued:"):
                stats["rescue_admitted"] += 1
            else:
                stats["rescue_not_admitted"] += 1
        else:
            stats["evaluated"] += 1
        stats["core_ok" if truthy(r.get("core_ok")) else "core_missing"] += 1
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build metrics.csv + per-name DQ reports.")
    ap.add_argument("--universe", default="data/processed/universe.csv")
    ap.add_argument("--cache-dir", default="data/raw")
    ap.add_argument("--out-csv", default="data/processed/metrics.csv")
    ap.add_argument("--dq-dir", default="output/dq")
    ap.add_argument("--summary", default="output/metrics_run_summary.txt")
    ap.add_argument("--config", default=None, help="path to thresholds.yaml (default: repo config)")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--tickers", default=None, help="restrict to comma-separated tickers")
    ap.add_argument("--live", action="store_true",
                    help="fetch missing companyfacts via EDGAR (unrestricted network only)")
    ap.add_argument("--resume", action="store_true",
                    help="skip names already present in --out-csv and append the rest "
                         "(for continuing an interrupted run)")
    args = ap.parse_args(argv)

    thresholds = load_thresholds(args.config)
    floor, ceiling = _band(thresholds)
    price_store = load_price_store(args.cache_dir)
    rows = load_universe(args.universe, only_survivors=True)
    if args.tickers:
        want = {t.strip().upper() for t in args.tickers.split(",")}
        rows = [r for r in rows if r["ticker"].upper() in want]
    if args.limit:
        rows = rows[: args.limit]

    client = None
    if args.live:
        from src.config import get_edgar_user_agent
        from src.fundamentals.edgar_client import EdgarClient
        client = EdgarClient(user_agent=get_edgar_user_agent(), cache_dir=args.cache_dir)

    Path(args.dq_dir).mkdir(parents=True, exist_ok=True)
    Path(args.out_csv).parent.mkdir(parents=True, exist_ok=True)

    # --- resume support ----------------------------------------------------
    # A full live run takes hours, and anything can end it early: a closed
    # laptop, a dropped connection, an accidental Ctrl-C. Rows are therefore
    # written and flushed as they are computed rather than held in memory
    # until the end, and --resume picks up from whatever is already on disk.
    #
    # Note this is separate from the companyfacts cache, which already makes
    # re-fetching cheap WITHIN a UTC day. Resume additionally preserves the
    # computation, and is what saves a run that spans midnight (after which
    # the cache key rolls over and everything would otherwise re-download).
    out_rows: list[dict] = []
    done_tickers: set[str] = set()
    resuming = bool(args.resume) and Path(args.out_csv).exists()
    if resuming:
        with open(args.out_csv, newline="", encoding="utf-8") as f:
            for prior in csv.DictReader(f):
                out_rows.append(prior)
                done_tickers.add(str(prior.get("ticker", "")).upper())
        rows = [r for r in rows if r["ticker"].upper() not in done_tickers]
        print(f"resume: {len(done_tickers)} name(s) already done, {len(rows)} to go")
    elif args.resume:
        print(f"resume: no existing {args.out_csv}; starting fresh")

    csv_file = open(args.out_csv, "a" if resuming else "w", newline="", encoding="utf-8")
    writer = csv.DictWriter(csv_file, fieldnames=csv_fieldnames())
    if not resuming:
        writer.writeheader()
        csv_file.flush()

    def emit(row: dict) -> None:
        """Record a finished row and put it on disk immediately, so an
        interrupted run loses at most the name in flight."""
        out_rows.append(row)
        writer.writerow({k: row.get(k, "") for k in csv_fieldnames()})
        csv_file.flush()

    for r in rows:
        ticker, cik = r["ticker"], r["cik"]
        cf = load_companyfacts(cik, cache_dir=args.cache_dir, client=client)
        if cf is None:
            emit({
                "ticker": ticker, "cik": cik,
                "tier": "evaluated" if r.get("market_cap") else "rescue",
                "rescue_status": "", "core_ok": False, "core_missing": "",
                "reason": "companyfacts not available (no XBRL facts filed, or fetch failed — see EDGAR 404)",
                **{k: "" for k in csv_fieldnames() if k not in
                   ("ticker", "cik", "tier", "rescue_status", "core_ok", "core_missing", "reason")},
            })
            continue

        mcap = float(r["market_cap"]) if r.get("market_cap") else None
        px = price_store.get(ticker.upper(), {})
        rescue_status = ""
        tier = "evaluated"
        is_multi = str(r.get("is_multi_class_shares", "")).lower() == "true"
        shares_source = "universe_frames"

        if mcap is None:
            tier = "rescue"
            mcap, sh, admitted, reason = rescue_market_cap(cf, px.get("close"), floor, ceiling)
            rescue_status = reason
            is_multi = sh.is_multi_class
            shares_source = "dei_companyfacts"
            if not admitted:
                mcap = None  # do not feed an out-of-band / uncomputable cap to EV metrics

        m = MarketInput(ticker=ticker, cik=cik, tier=tier, market_cap=mcap,
                        price=px.get("close"), price_as_of=px.get("as_of"),
                        price_source=px.get("source"), is_multi_class=is_multi,
                        shares_source=shares_source)
        ms = compute_all(cf, m)
        emit(build_row(ticker, cik, tier, ms, rescue_status))

        dq = build_dq(ms)
        (Path(args.dq_dir) / f"{ticker}.md").write_text(render_markdown(dq), encoding="utf-8")

    csv_file.close()

    # Stats are derived from the finished rows rather than counted during the
    # loop, so a resumed run reports totals for the WHOLE file (including the
    # part written by the earlier attempt), not just this invocation.
    stats = _summarize(out_rows)

    summary = [
        "Metrics build run summary",
        f"generated: {date.today().isoformat()}",
        f"universe survivors processed: {stats['total']}",
        f"  tier=evaluated (mcap known): {stats['evaluated']}",
        f"  tier=rescue admitted (dei shares x price within D1 band): {stats['rescue_admitted']}",
        f"  tier=rescue NOT admitted (recorded why): {stats['rescue_not_admitted']}",
        f"  companyfacts unavailable (cache miss): {stats['no_companyfacts']}",
        f"core inputs resolved: {stats['core_ok']}",
        f"core inputs missing (metrics=null+reason): {stats['core_missing']}",
        "",
        "Note: rescue admission applies the D1 cap band from config as universe",
        "membership completion (same band as tier-a), NOT a screen gate. No GM/PE/",
        "FCF gate, score, or company judgement is applied here (division of labor).",
    ]
    Path(args.summary).parent.mkdir(parents=True, exist_ok=True)
    Path(args.summary).write_text("\n".join(summary) + "\n", encoding="utf-8")
    print("\n".join(summary))
    print(f"\nwrote {args.out_csv} ({len(out_rows)} rows), per-name DQ -> {args.dq_dir}/")


if __name__ == "__main__":
    main()
