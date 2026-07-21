"""Screen-stage data layer (WP-5).

`data/processed/metrics.csv` (frozen at whatever commit produced it) carries
every scalar D-register metric with provenance, but it does NOT carry two
things the gates need:

  1. `market_cap` itself (only ratios that consume it, e.g. `trailing_pe_mcap`,
     are persisted — the underlying market cap for rescue-admitted names was
     never written to a column).
  2. Per-fiscal-year FCF history (D7's "positive FCF in majority of last 3
     fiscal years" gate input) — `FundamentalBundle.fcf_history` exists only
     transiently inside `src/metrics/build.py`'s run, never persisted.

Both are deterministic functions of data that IS already frozen:
cached `companyfacts` JSON (`data/raw/companyfacts/`, untouched since the
metrics run), `data/processed/universe.csv` (market_cap for tier=evaluated
names), and the frozen price store (`data/raw/prices/prices_<date>.json`,
used to recompute rescue-tier market cap exactly as `src/metrics/build.py`
did). Re-deriving them here is NOT a new fetch and NOT a re-run of the
metrics stage against live data — it replays the exact same frozen inputs
through the exact same functions (`src/metrics/library.py::build_bundle`,
`src/metrics/build.py::rescue_market_cap`) that produced `metrics.csv` in
the first place, so the recomputed values are bit-identical to what would
have been written had the build stage persisted them. No network access
occurs anywhere in this module.

DIVISION OF LABOR: this module joins/recomputes; it does not gate, score, or
judge. Every function here is a pure data-plumbing step.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from src.metrics.build import rescue_market_cap
from src.metrics.library import FundamentalBundle, MarketInput, MetricSet, build_bundle, compute_all
from src.metrics.loaders import load_companyfacts, load_price_store, load_universe
from src.fundamentals.ttm import count_non_statement_facts
from src.screen.integrity import load_cached_recent_filing_dates, load_cached_recent_forms

# Source of truth is config/thresholds.yaml's screen_staleness.flow_stale_days
# (gates.py reads it and passes stale_days= explicitly into is_flow_stale()).
# This module-level constant is ONLY a fallback default for callers that
# don't pass a config value (e.g. ad-hoc scripts, early unit tests written
# before the config key existed) — never treat it as the dial itself.
# Same convention/value as src/metrics/dq.py's per-name DQ report (STALE_DAYS
# = 120 there, for the identical purpose: a contributing TTM flow item whose
# period_end lags the name's primary/anchor period is likely a tag the filer
# stopped reporting). WP-5 applies the same threshold to whichever flow feeds
# a GATE input specifically (interest_coverage's interest expense,
# trailing_pe_mcap's net income) — the existing staleness guard covers
# balance-sheet instants only, but TTM flows can go stale independently too
# (e.g. FIZZ's interest_coverage carried a 2020 interest expense figure), so
# this module closes that gap for gate-facing consumption without touching
# the frozen metrics.csv or src/metrics/ at all.
FLOW_STALE_DAYS = 120


@dataclass
class ScreenInput:
    """Everything a name's gates/composite need, joined from frozen sources.
    One row per `metrics.csv` survivor (1,112 total, incl. core-missing rows
    carried through with reason)."""

    ticker: str
    cik: str
    tier: str
    core_ok: bool
    core_missing: list[str]
    market_cap: Optional[float]
    bundle: Optional[FundamentalBundle]
    metric_set: Optional[MetricSet]
    load_note: Optional[str] = None  # set when companyfacts/bundle could not be rebuilt
    # Inputs for src/screen/integrity.py's flags. Carried on the row rather
    # than re-read later so the integrity layer stays offline and pure.
    universe_row: Optional[dict] = None
    recent_forms: Optional[list] = None
    recent_filing_dates: Optional[list] = None
    sibling_tickers: Optional[list] = None
    non_statement_forms: Optional[dict] = None


def _band(thresholds: dict) -> tuple[float, float]:
    mc = thresholds["market_cap"]
    return float(mc["floor_usd"]), float(mc["ceiling_usd"])


def load_metrics_rows(path: Path | str = "data/processed/metrics.csv") -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_screen_inputs(
    metrics_rows: list[dict],
    thresholds: dict,
    universe_path: Path | str = "data/processed/universe.csv",
    cache_dir: Path | str = "data/raw",
) -> list[ScreenInput]:
    """Recompute the market_cap + FundamentalBundle each row needs, from the
    same frozen inputs the metrics stage used. Offline; no `client` is ever
    passed to `load_companyfacts`, so a cache miss returns None rather than
    fetching — identical behavior to how the frozen metrics.csv row would
    already show `core_ok=False` / `reason=companyfacts not available` in
    that case (see src/metrics/build.py)."""
    floor, ceiling = _band(thresholds)
    price_store = load_price_store(cache_dir)
    _universe_list = load_universe(universe_path, only_survivors=True)
    universe_rows = {r["ticker"].upper(): r for r in _universe_list}
    # CIK -> every listed ticker that survived universe assembly. More than
    # one means the issuer has multiple listed share classes, which is the
    # only reliable dual-class signal available (see
    # src/screen/integrity.py::check_multi_class). Built once here rather
    # than per row.
    tickers_by_cik: dict[str, list] = {}
    for _r in _universe_list:
        tickers_by_cik.setdefault(str(_r.get("cik", "")).strip(), []).append(_r.get("ticker"))

    out: list[ScreenInput] = []
    for row in metrics_rows:
        ticker = row["ticker"]
        cik = row["cik"]
        tier = row.get("tier", "")
        core_ok = str(row.get("core_ok", "")).strip().lower() == "true"
        core_missing = [x for x in (row.get("core_missing") or "").split("|") if x]

        cf = load_companyfacts(cik, cache_dir=cache_dir, client=None)
        if cf is None:
            out.append(ScreenInput(
                ticker=ticker, cik=cik, tier=tier, core_ok=False, core_missing=core_missing,
                market_cap=None, bundle=None, metric_set=None,
                load_note="companyfacts not available in frozen cache (matches metrics.csv reason)",
            ))
            continue

        urow = universe_rows.get(ticker.upper(), {})
        mcap = float(urow["market_cap"]) if urow.get("market_cap") else None
        px = price_store.get(ticker.upper(), {})
        if mcap is None:
            mcap, _sh, admitted, _reason = rescue_market_cap(cf, px.get("close"), floor, ceiling)
            if not admitted:
                mcap = None

        m = MarketInput(ticker=ticker, cik=cik, tier=tier, market_cap=mcap,
                        price=px.get("close"), price_as_of=px.get("as_of"),
                        price_source=px.get("source"))
        ms = compute_all(cf, m)
        bundle = ms.bundle

        out.append(ScreenInput(
            ticker=ticker, cik=cik, tier=tier, core_ok=ms.core_ok,
            core_missing=list(ms.core_missing), market_cap=mcap,
            bundle=bundle, metric_set=ms,
            universe_row=urow or None,
            sibling_tickers=tickers_by_cik.get(str(cik).strip()),
            recent_forms=load_cached_recent_forms(cik, cache_dir=cache_dir),
            recent_filing_dates=load_cached_recent_filing_dates(cik, cache_dir=cache_dir),
            non_statement_forms=count_non_statement_facts(cf, "NetIncomeLoss"),
        ))
    return out


# ---------------------------------------------------------------------------
# Gate-facing flow staleness (closes the "TTM flows can still be stale" gap)
# ---------------------------------------------------------------------------

def flow_anchor(b: FundamentalBundle) -> Optional[date]:
    """Same anchor definition as src/metrics/dq.py: newest period_end among
    the three core resolved inputs (revenue, net_income, cfo)."""
    ends = [res.period_end for res in (b.revenue, b.net_income, b.cfo) if res.ok and res.period_end]
    return max(ends) if ends else None


def is_flow_stale(res_period_end: Optional[date], anchor: Optional[date],
                  stale_days: int = FLOW_STALE_DAYS) -> bool:
    if res_period_end is None or anchor is None:
        return False
    return (anchor - res_period_end).days > stale_days
