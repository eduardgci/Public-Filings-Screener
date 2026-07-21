"""WP-2b Definition-of-Done command: assemble the universe and apply D9
exclusions end to end — fully free data stack, no vendor keys (D11 revision,
2026-07-08).

Run: python3 -m src.universe.build

Pipeline (per WP-2b spec item 7's documented order):
  1. Fetch/cache company_tickers_exchange.json (src.universe.exchange_client)
     -> base universe list AND exchange field, providing the stock list +
     profile exchange field.
  2. Fetch/cache EDGAR submissions per CIK (src.universe.sic_lookup) -> SIC
     code, 20-F/40-F form history (ADR/FPI), and 10-K/10-Q filing history
     (filer-type / non-operating-company check).
  3. Run exchange filter -> SIC exclusions (financials/REITs-BDCs/SPACs) ->
     ADR/FPI -> filer-type check (src.universe.exclusions, stages 1-6).
  4. For the survivors of stage 3 ONLY (never the full ~7,000-name raw
     list, per spec item 3): fetch shares outstanding from the XBRL frames
     API (src.fundamentals.frames_client + src.market.shares) and prices
     from yfinance/Stooq (src.market.prices), compute market cap
     (src.market.market_cap), and run the market_cap band stage.
  5. Write data/processed/universe.csv, print + save the funnel summary to
     output/, and copy the active config next to the output for provenance.

This module orchestrates; it does not decide policy. Every exclusion rule
and numeric bound comes from config/thresholds.yaml via src.config.load_thresholds.
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, timedelta
from pathlib import Path

from src.config import REPO_ROOT, THRESHOLDS_PATH, get_edgar_user_agent, load_thresholds
from src.fundamentals.cache import today_utc
from src.fundamentals.errors import ConfigError
from src.fundamentals.frames_client import FramesClient
from src.market.market_cap import compute_market_cap
from src.market.prices import PriceOutcome, StooqSource, YfinanceBatchSource, fetch_prices
from src.market.shares import fetch_shares_outstanding
from src.report.run_config_snapshot import run_timestamp, snapshot_config
from src.universe.exchange_client import ExchangeClient
from src.universe.exclusions import (
    FILER_HISTORY_LOOKBACK_MONTHS,
    UniverseRow,
    run_market_cap_exclusion,
    run_pre_market_exclusions,
)
from src.universe.sic_lookup import SicLookupClient

UNIVERSE_CSV_PATH = REPO_ROOT / "data" / "processed" / "universe.csv"
FUNNEL_SUMMARY_PATH = REPO_ROOT / "output" / "universe_funnel_summary.txt"
DATA_QUALITY_PATH = REPO_ROOT / "output" / "universe_data_quality_report.txt"
OUTPUT_DIR = REPO_ROOT / "output"

CSV_COLUMNS = [
    "ticker",
    "cik",
    "name",
    "exchange",
    "sic",
    "market_cap",
    "as_of",
    "excluded",
    "exclusion_reason",
    "is_multi_class_shares",
    "shares_frame_used",
    "price_source",
    "price_as_of",
]


def build_pre_market_universe(
    exchange_client: ExchangeClient,
    sic_client: SicLookupClient,
    config: dict,
    fetch_date: date | None = None,
    limit: int | None = None,
) -> tuple[list[UniverseRow], list[str]]:
    """Stage 1-2 of the pipeline: fetch base list + EDGAR submissions, join
    into UniverseRow objects. Does NOT run exclusions yet and does NOT
    touch shares/prices — those only happen for the stage-3 survivor set
    (see build_universe()). `limit` truncates the ticker list for fast
    local smoke tests only (never used by the real DoD run).
    """
    fetch_date = fetch_date or today_utc()
    as_of = fetch_date.isoformat()
    fetch_failure_notes: list[str] = []

    listings = exchange_client.fetch_listings(fetch_date=fetch_date)
    if limit is not None:
        listings = listings[:limit]

    ciks_by_ticker = {listing.ticker: listing.cik for listing in listings}
    submission_outcomes = sic_client.fetch_submission_info_batch(ciks_by_ticker, fetch_date=fetch_date)
    submissions_by_ticker = {}
    for outcome in submission_outcomes:
        if outcome.ok:
            submissions_by_ticker[outcome.ticker] = outcome.info
        else:
            fetch_failure_notes.append(
                f"EDGAR submissions fetch failed for {outcome.ticker} "
                f"(CIK {outcome.cik}): {outcome.error.to_message()}"
            )

    filer_history_cutoff = date(fetch_date.year, fetch_date.month, 1) - timedelta(
        days=30 * FILER_HISTORY_LOOKBACK_MONTHS
    )

    rows: list[UniverseRow] = []
    for listing in listings:
        submission = submissions_by_ticker.get(listing.ticker)

        if submission is None:
            row = UniverseRow(
                ticker=listing.ticker,
                cik=listing.cik,
                name=listing.name,
                exchange=listing.exchange,
                sic=None,
                market_cap=None,
                as_of=as_of,
                sic_unknown=True,
            )
            row.exclude("fetch_failure", "missing data: EDGAR submissions")
            rows.append(row)
            continue

        row = UniverseRow(
            ticker=listing.ticker,
            cik=listing.cik,
            name=listing.name,
            exchange=listing.exchange,
            sic=submission.sic,
            market_cap=None,  # filled in after shares+price fetch, stage 3 survivors only
            as_of=as_of,
            files_20f_or_40f=submission.files_20f_or_40f,
            has_recent_operating_filing=submission.has_operating_company_filing_since(filer_history_cutoff),
        )
        rows.append(row)

    return rows, fetch_failure_notes


def build_universe(
    exchange_client: ExchangeClient,
    sic_client: SicLookupClient,
    frames_client: FramesClient,
    price_batch_source,
    price_fallback_source,
    config: dict,
    fetch_date: date | None = None,
    limit: int | None = None,
    price_cache_path=None,
) -> tuple[list[UniverseRow], list, list[str], list[str]]:
    """Run the full fetch -> pre-market exclude -> shares/price -> cap-band
    pipeline. Returns (rows, funnel, data_quality_notes, fetch_failure_notes).

    Pipeline order matches WP-2b spec item 7 exactly: exchange filter -> SIC
    exclusions -> filer-type check -> shares+price+cap band. Stages 1-6 run
    via run_pre_market_exclusions() BEFORE any shares/price fetch (so we
    never price names that don't need it, per spec item 3); stage 7
    (market_cap) runs once via run_market_cap_exclusion() after shares/price
    are fetched for the stage-1-6 survivor set only. Each row list is only
    ever passed through each stage once — no double-counting or duplicated
    data-quality notes (see exclusions.py's run_pre_market_exclusions /
    run_market_cap_exclusion docstrings for why this replaced an earlier
    two-pass-over-run_exclusions() design).
    """
    fetch_date = fetch_date or today_utc()
    rows, fetch_failure_notes = build_pre_market_universe(
        exchange_client, sic_client, config, fetch_date=fetch_date, limit=limit
    )

    # --- Stages 1-6: exchange -> SIC exclusions -> ADR/FPI -> filer-type ---
    pre_market_result = run_pre_market_exclusions(rows, config)

    survivors = pre_market_result.surviving()
    survivor_ciks = [r.cik for r in survivors]

    # --- Stage 3 shares + price fetch: ONLY the pass-1 survivor set --------
    # (spec item 3: "never price the full ~7,000-name list")
    shares_by_cik, shares_notes = fetch_shares_outstanding(
        frames_client, survivor_ciks, as_of=fetch_date, fetch_date=fetch_date
    )
    survivor_tickers = [r.ticker for r in survivors]
    price_outcomes, price_notes = fetch_prices(
        survivor_tickers, price_batch_source, price_fallback_source, cache_path=price_cache_path
    )
    price_by_ticker: dict[str, PriceOutcome] = {o.sec_ticker: o for o in price_outcomes}

    price_fetch_failures: list[str] = []
    for row in survivors:
        shares_result = shares_by_cik.get(row.cik)
        price_outcome = price_by_ticker.get(row.ticker)

        shares_val = shares_result.shares if shares_result else None
        frame_used = shares_result.frame_used if shares_result else None
        is_multi_class = shares_result.is_multi_class if shares_result else False

        if price_outcome is not None and price_outcome.ok:
            price_val = price_outcome.price.close
            price_source = price_outcome.price.source
            price_as_of = price_outcome.price.as_of
        else:
            price_val = None
            price_source = None
            price_as_of = None
            if price_outcome is not None and not price_outcome.ok:
                price_fetch_failures.append(f"{row.ticker}: price fetch failed: {price_outcome.error}")

        mc_result = compute_market_cap(
            cik=row.cik,
            ticker=row.ticker,
            shares=shares_val,
            shares_frame_used=frame_used,
            price=price_val,
            price_as_of=price_as_of,
            price_source=price_source,
            is_multi_class_shares=is_multi_class,
        )
        row.market_cap = mc_result.market_cap
        row.shares_frame_used = mc_result.shares_frame_used
        row.price_source = mc_result.price_source
        row.price_as_of = mc_result.price_as_of
        row.is_multi_class_shares = mc_result.is_multi_class_shares

    # --- Stage 7: market_cap band, now that market_cap is filled for the ---
    # stage-1-6 survivor set. Funnel chains onto pre_market_result.funnel so
    # the final summary reads as one continuous 7-stage pipeline.
    market_cap_result = run_market_cap_exclusion(rows, config, starting_funnel=pre_market_result.funnel)

    combined_dq_notes = (
        pre_market_result.data_quality_notes + shares_notes + price_notes + market_cap_result.data_quality_notes
    )
    all_fetch_failures = fetch_failure_notes + price_fetch_failures

    return market_cap_result.rows, market_cap_result.funnel, combined_dq_notes, all_fetch_failures


def write_universe_csv(rows: list[UniverseRow], path: Path = UNIVERSE_CSV_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.to_dict())


def format_funnel_summary(funnel, data_quality_notes: list[str], fetch_failure_notes: list[str]) -> str:
    lines = ["Universe assembly funnel summary", "=" * 40]
    for stage in funnel:
        lines.append(
            f"{stage.stage:20s} excluded={stage.excluded_this_stage:6d}  "
            f"remaining={stage.remaining_after_stage:6d}"
        )
    lines.append("")
    lines.append(f"Data-quality notes ({len(data_quality_notes)}):")
    for note in data_quality_notes:
        lines.append(f"  - {note}")
    lines.append("")
    lines.append(f"Fetch failures ({len(fetch_failure_notes)}):")
    for note in fetch_failure_notes:
        lines.append(f"  - {note}")
    return "\n".join(lines)


def write_funnel_summary(text: str, path: Path = FUNNEL_SUMMARY_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")


def main(argv=None) -> int:
    # Every other stage accepts --config; this one has to as well, or a run
    # driven by an alternate config file would silently assemble its universe
    # from the DEFAULT thresholds while the later stages used the custom one
    # — producing a coherent-looking result built on mismatched dials.
    ap = argparse.ArgumentParser(
        description="Build the SEC universe: exclusions + cap band -> universe.csv.")
    ap.add_argument("--config", default=None,
                    help="path to thresholds.yaml (default: repo config)")
    ap.add_argument("--limit", type=int, default=None,
                    help="stop after N base-universe rows (smoke-testing only)")
    args = ap.parse_args(argv)

    try:
        user_agent = get_edgar_user_agent()
        exchange_client = ExchangeClient(user_agent=user_agent)
        sic_client = SicLookupClient(user_agent=user_agent)
        frames_client = FramesClient(user_agent=user_agent)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    config = load_thresholds(args.config)
    config_path = Path(args.config) if args.config else THRESHOLDS_PATH
    fetch_date = today_utc()
    price_batch_source = YfinanceBatchSource(as_of=fetch_date)
    price_fallback_source = StooqSource()

    print("Fetching company_tickers_exchange.json ...")
    rows, funnel, data_quality_notes, fetch_failure_notes = build_universe(
        exchange_client,
        sic_client,
        frames_client,
        price_batch_source,
        price_fallback_source,
        config,
        fetch_date=fetch_date,
        limit=args.limit,
        price_cache_path=REPO_ROOT / "data" / "raw" / "prices" / f"prices_{fetch_date.isoformat()}.json",
    )

    write_universe_csv(rows)
    print(f"Wrote {len(rows)} rows to {UNIVERSE_CSV_PATH}")

    summary_text = format_funnel_summary(funnel, data_quality_notes, fetch_failure_notes)
    print()
    print(summary_text)
    write_funnel_summary(summary_text)

    snapshot_path = snapshot_config(config_path, OUTPUT_DIR, run_label="universe")
    print(f"\nConfig snapshot: {snapshot_path}")

    survivors = sum(1 for r in rows if not r.excluded)
    print(f"\nUniverse: {survivors} surviving / {len(rows)} total as of {run_timestamp()}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
