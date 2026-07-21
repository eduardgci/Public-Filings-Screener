"""Integrity flags: known false-positive categories, surfaced per name.

A name can clear every gate in `src/screen/gates.py` and still be a
mechanical artifact rather than a cheap company. This module detects the
recognizable shapes of that problem and attaches a flag to the row.

DESIGN: FLAG, NEVER EXCLUDE. Every check here is a heuristic, and a
heuristic that silently deletes rows costs real names for reasons the
reader can't see. So nothing in this module changes gate pass/fail or the
composite score — it only adds `integrity_flags` / `integrity_notes`
columns to `screen_results.csv`. A flagged name still ranks; the reader is
told what to check before trusting its multiple.

That division of labor is the same one the rest of the repo follows: the
pipeline computes and surfaces, the person decides.

Flags emitted (see `FLAG_DESCRIPTIONS` for the reader-facing text):

  proxy_data_present   Non-statement XBRL (typically DEF 14A pay-versus-
                       performance) exists in this name's payload. The
                       stitcher now filters these at the source, so this
                       is an advisory that the payload is the polluted
                       shape, not a claim that a metric is wrong.
  implausible_gm       Gross margin outside [-1, 1] — arithmetically
                       impossible for a real operating company; means the
                       revenue or COGS input is wrong.
  implausible_pe       A positive P/E below `pe_floor_implausible`. Not a
                       bargain: almost always a one-time gain, a tax
                       artifact, or a bad net-income stitch.
  tax_benefit_earnings TTM net income exceeds pretax income, i.e. income
                       tax was a net *benefit*. Cheapness on that basis is
                       an accounting event, not operating performance.
  negative_equity      Book equity below zero. Legitimate for some
                       buyback-heavy names, but it breaks ROIC's
                       denominator and warrants a look.
  dual_class_mcap      Issuer has multiple listed share classes, so market
                       cap (and every multiple built on it) depends on
                       summing all classes correctly.
  thin_revenue         TTM revenue at or near zero while still resolving
                       core inputs — the shape of a contingent-value right
                       or similar non-operating instrument rather than an
                       operating company.
  pending_ma           Merger-related filings in recent EDGAR history. A
                       name under a signed cash deal trades at deal price;
                       its "discount" is deal risk, not mispricing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# --- thresholds -------------------------------------------------------------
# These are detection bounds for *arithmetic impossibility and implausibility*,
# not screening opinions, so they live here as named constants rather than in
# config/thresholds.yaml. Changing one changes what gets flagged for review; it
# never changes what passes a gate.

GM_MIN_PLAUSIBLE = -1.0     # GM below -100% means COGS > 2x revenue
GM_MAX_PLAUSIBLE = 1.0      # GM above 100% is arithmetically impossible
PE_FLOOR_IMPLAUSIBLE = 3.0  # positive P/E under 3x is nearly always an artifact
THIN_REVENUE_USD = 1_000_000.0  # TTM revenue at/below this is not an operating business

# Forms that indicate this issuer is (or may be) THE TARGET of a business
# combination — the case where price is pinned to a deal rather than to
# fundamentals.
#
# DEFM14A / PREM14A are merger proxies: the company is asking ITS OWN
# shareholders to approve a merger. That is the target-side signal.
#
# S-4 is deliberately EXCLUDED. An S-4 registers securities issued as deal
# consideration, so it is normally filed by the ACQUIRER — a company that
# bought someone else, whose own price is not deal-pinned at all. Including
# it flagged roughly a third of survivors and mostly identified acquirers,
# which is the opposite of what this check is for.
MERGER_FORMS = frozenset({"DEFM14A", "PREM14A", "DEFM14C", "PREM14C"})

# Only filings inside this window count. `filings.recent` reaches back ~1000
# filings, which for a busy issuer can span years — without a date bound, a
# deal that closed long ago keeps firing forever.
MERGER_LOOKBACK_DAYS = 400

FLAG_DESCRIPTIONS: dict[str, str] = {
    "proxy_data_present": "Non-statement XBRL (e.g. proxy pay-versus-performance) present in payload; filtered from stitching, but verify net income against the filing",
    "implausible_gm": "Gross margin outside [-100%, 100%] — a revenue or cost-of-revenue input is wrong",
    "implausible_pe": f"Positive P/E below {PE_FLOOR_IMPLAUSIBLE:.0f}x — check for one-time gains or a bad net-income stitch",
    "tax_benefit_earnings": "TTM net income exceeds pretax income (net tax benefit) — earnings are not operating-driven",
    "negative_equity": "Negative book equity — ROIC denominator is unreliable",
    "dual_class_mcap": "Multiple listed share classes — market cap depends on summing all classes",
    "thin_revenue": "TTM revenue at or near zero — may be a non-operating instrument, not an operating company",
    "pending_ma": "Merger-related filings in recent EDGAR history — price may be pinned to a deal, not a mispricing",
}


@dataclass
class IntegrityResult:
    """Flags for one name. Never affects gating or ranking."""

    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.flags

    def add(self, flag: str, note: Optional[str] = None) -> None:
        if flag not in self.flags:
            self.flags.append(flag)
        if note:
            self.notes.append(note)

    def as_columns(self) -> dict[str, str]:
        """Pipe-delimited, matching how the rest of the pipeline writes
        multi-valued CSV cells (`core_missing`, `failing_gates`)."""
        return {
            "integrity_flags": "|".join(self.flags),
            "integrity_notes": " ; ".join(self.notes),
        }


def _val(metric_set, name: str) -> Optional[float]:
    """Metric value if it resolved, else None. Tolerates a missing metric."""
    if metric_set is None:
        return None
    m = (metric_set.metrics or {}).get(name)
    if m is None or not m.ok:
        return None
    return m.value


def check_metrics(metric_set) -> IntegrityResult:
    """Ratio-level checks: arithmetic impossibility and implausibility."""
    r = IntegrityResult()
    if metric_set is None:
        return r

    gm = _val(metric_set, "gross_margin_ttm")
    if gm is not None and not (GM_MIN_PLAUSIBLE <= gm <= GM_MAX_PLAUSIBLE):
        r.add("implausible_gm", f"gross_margin_ttm={gm:.3f} outside plausible bounds")

    pe = _val(metric_set, "trailing_pe_mcap")
    if pe is not None and 0 < pe < PE_FLOOR_IMPLAUSIBLE:
        r.add("implausible_pe", f"trailing_pe_mcap={pe:.2f}")

    return r


def _resolved(res) -> Optional[float]:
    """Value of a stitched result, or None.

    Handles both result types the bundle carries: `TTMResult` (flows,
    exposes `.ok`) and `InstantValue` (balance-sheet items, which do NOT
    expose `.ok`). Reading `.value` directly is the one thing both share.
    """
    if res is None:
        return None
    return getattr(res, "value", None)


def check_bundle(bundle) -> IntegrityResult:
    """Statement-level checks that a ratio alone would not reveal."""
    r = IntegrityResult()
    if bundle is None:
        return r

    ni = _resolved(getattr(bundle, "net_income", None))
    pretax = _resolved(getattr(bundle, "pretax_income", None))
    if ni is not None and pretax is not None and ni > pretax:
        # Income tax was a net benefit — a valuation-allowance release or
        # similar one-time item. Earnings (and any P/E built on them) are
        # not describing operating performance.
        r.add(
            "tax_benefit_earnings",
            f"net_income={ni:,.0f} > pretax_income={pretax:,.0f}",
        )

    eq = _resolved(getattr(bundle, "equity", None))
    if eq is not None and eq < 0:
        r.add("negative_equity", f"equity={eq:,.0f}")

    rev = _resolved(getattr(bundle, "revenue", None))
    if rev is not None and rev <= THIN_REVENUE_USD:
        r.add("thin_revenue", f"ttm_revenue={rev:,.0f}")

    return r


def check_multi_class(
    universe_row: Optional[dict],
    sibling_tickers: Optional[list] = None,
) -> IntegrityResult:
    """Dual-/multi-class detection.

    TWO independent signals, because the first one rarely fires:

    1. `sibling_tickers` — other tickers sharing this row's CIK in the
       universe. Two listed tickers on one CIK IS a dual-class company
       (GOOG/GOOGL, LEN/LEN-B). This is the signal that actually works: it
       comes from SEC's own ticker-to-CIK map, which the pipeline already
       downloads.

    2. `is_multi_class_shares` on the universe row, set when the XBRL
       frames endpoint returned more than one cover-page shares fact for
       the CIK. Kept because it costs nothing, but note that the frames
       API returns one fact per entity in practice, so this almost never
       fires. Its absence means nothing.

    Why it matters: market cap is shares x price. With multiple listed
    classes, the price of one class and the share count of another (or of
    all classes combined) silently produce a wrong market cap — and every
    valuation multiple built on it inherits the error.

    Note that `companyfacts` cannot resolve this: the API strips the
    dimensional (`ClassOfStockAxis`) breakdown, so per-class cover-page
    facts are not present. Multiple same-date facts there are restatements
    across filings, not share classes. Reading classes out of XBRL directly
    would require parsing raw instance documents.
    """
    r = IntegrityResult()
    if not universe_row and not sibling_tickers:
        return r

    if sibling_tickers:
        others = sorted({str(t).upper() for t in sibling_tickers if t})
        this = str((universe_row or {}).get("ticker", "")).upper()
        others = [t for t in others if t and t != this]
        if others:
            r.add(
                "dual_class_mcap",
                f"other listed class(es) on the same CIK: {', '.join(others)}",
            )

    raw = str((universe_row or {}).get("is_multi_class_shares", "")).strip().lower()
    if raw in {"true", "1", "yes"}:
        r.add(
            "dual_class_mcap",
            "shares outstanding summed across share classes",
        )
    return r


def check_merger_history(
    recent_forms: Optional[list[str]],
    filing_dates: Optional[list] = None,
    as_of=None,
) -> IntegrityResult:
    """Pending-M&A heuristic from EDGAR filing history.

    `recent_forms` is the issuer's recent form list (submissions
    `filings.recent.form`). `filing_dates` is the parallel `filingDate`
    array; when supplied, only filings within MERGER_LOOKBACK_DAYS of
    `as_of` (default today) count. Without dates the check still runs, but
    unbounded — a stale deal can keep firing, so callers should pass dates.

    A hit is a strong but not conclusive signal: the deal may have closed
    or been terminated. Hence a flag, never an exclusion.
    """
    from datetime import date as _date, datetime as _dt, timedelta

    r = IntegrityResult()
    if not recent_forms:
        return r

    targets = {m.upper() for m in MERGER_FORMS}
    cutoff = None
    if filing_dates is not None and len(filing_dates) == len(recent_forms):
        anchor = as_of or _date.today()
        cutoff = anchor - timedelta(days=MERGER_LOOKBACK_DAYS)

    hits = set()
    for i, f in enumerate(recent_forms):
        if not f or f.strip().upper() not in targets:
            continue
        if cutoff is not None:
            raw = filing_dates[i]
            try:
                d = raw if isinstance(raw, _date) else _dt.strptime(str(raw), "%Y-%m-%d").date()
            except (ValueError, TypeError):
                # Unparseable date: keep the hit rather than silently drop a
                # real signal on a formatting problem.
                d = None
            if d is not None and d < cutoff:
                continue
        hits.add(f.strip().upper())

    if hits:
        window = f" (last {MERGER_LOOKBACK_DAYS}d)" if cutoff is not None else ""
        r.add("pending_ma", f"merger proxy filed{window}: {', '.join(sorted(hits))}")
    return r


def evaluate(
    metric_set=None,
    bundle=None,
    universe_row: Optional[dict] = None,
    recent_forms: Optional[list[str]] = None,
    non_statement_forms: Optional[dict] = None,
    recent_filing_dates: Optional[list] = None,
    as_of=None,
    sibling_tickers: Optional[list] = None,
) -> IntegrityResult:
    """Run every check for one name and merge the results.

    Every argument is optional: a caller with only a metric set still gets
    the ratio checks, and a missing input never raises. Absent data yields
    no flag rather than a false one.
    """
    out = IntegrityResult()

    if non_statement_forms:
        detail = ", ".join(f"{k}x{v}" for k, v in sorted(non_statement_forms.items()))
        out.add("proxy_data_present", f"non-statement XBRL filtered: {detail}")

    for part in (
        check_metrics(metric_set),
        check_bundle(bundle),
        check_multi_class(universe_row, sibling_tickers),
        check_merger_history(recent_forms, recent_filing_dates, as_of),
    ):
        for f in part.flags:
            if f not in out.flags:
                out.flags.append(f)
        out.notes.extend(part.notes)

    return out


def describe(flags: list[str]) -> list[str]:
    """Reader-facing explanation for each flag, for the funnel/report layer."""
    return [FLAG_DESCRIPTIONS.get(f, f) for f in flags]


def load_cached_recent_forms(cik: str, cache_dir="data/raw") -> Optional[list[str]]:
    """Read an issuer's recent form list from the frozen submissions cache.

    The screen stage is offline by contract, so this reads only what the
    universe stage already fetched. Returns None when nothing is cached —
    which yields no flag, never a false one. If several fetch dates are
    cached, the newest file wins.
    """
    import json
    from pathlib import Path

    cik10 = str(cik).strip().lstrip("CIK").zfill(10)
    base = Path(cache_dir)
    # EdgarCache writes to <cache_dir>/<kind>/, and the submissions client is
    # itself configured with cache_dir="data/raw/submissions" — so real files
    # land at data/raw/submissions/submissions/. Accept both that nested
    # layout and the flat one, rather than assuming either.
    candidates = [
        base / "submissions" / "submissions",
        base / "submissions",
        base,
    ]
    matches: list[Path] = []
    for d in candidates:
        if d.is_dir():
            matches = sorted(d.glob(f"{cik10}__*.json"))
            if matches:
                break
    if not matches:
        return None
    try:
        with matches[-1].open(encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    forms = ((payload or {}).get("filings", {}) or {}).get("recent", {}).get("form", [])
    return list(forms) if isinstance(forms, list) else None


def load_cached_recent_filing_dates(cik: str, cache_dir="data/raw") -> Optional[list]:
    """The `filingDate` array parallel to `load_cached_recent_forms`.

    Returned separately (rather than zipped) so a length mismatch between
    the two arrays stays visible to the caller — SEC payloads occasionally
    ship mismatched parallel arrays, and `check_merger_history` falls back
    to an unbounded check rather than mis-pairing dates to forms.
    """
    import json
    from pathlib import Path

    cik10 = str(cik).strip().lstrip("CIK").zfill(10)
    base = Path(cache_dir)
    for d in (base / "submissions" / "submissions", base / "submissions", base):
        if not d.is_dir():
            continue
        matches = sorted(d.glob(f"{cik10}__*.json"))
        if not matches:
            continue
        try:
            with matches[-1].open(encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        dates = ((payload or {}).get("filings", {}) or {}).get("recent", {}).get("filingDate", [])
        return list(dates) if isinstance(dates, list) else None
    return None
