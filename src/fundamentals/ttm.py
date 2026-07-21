"""TTM (trailing-twelve-month) stitching from SEC XBRL companyfacts.

Scope (methodology.md WP-3 / Phase 1 rows 1c, and the history inputs 1e needs):
turn a raw `companyfacts` payload (as `EdgarClient` returns it, WP-1) into
trailing-twelve-month figures with full provenance, plus 5 fiscal years of
annual history for the stability metrics. This module does NOT compute ratios,
apply gates, score, or judge companies (division of labor) — it produces line
items with the us-gaap tag(s), accession number(s), and period end(s) that
produced each number, and it surfaces every ambiguity rather than guessing.

Design decisions (each documented in methodology.md as an assumption where it
could change a number):

  Restatements — the same logical period (start, end) can appear in multiple
  filings. We keep the value from the *most recently filed* accession (SEC's
  own convention for "current" data) and record every superseded value as a
  RestatementRecord. We never average.

  Duplicate tags — if a single concept reports two *different* values for the
  identical (start, end) within the *same* accession (a true duplicate, not a
  restatement), we do NOT average and do NOT silently pick one: we surface it
  as a DuplicateRecord and treat the period as unresolved for that concept.

  Quarter decomposition — TTM is built by tiling four contiguous discrete
  quarters. Companies file quarters three ways, often mixed: (1) discrete
  ~3-month facts directly; (2) year-to-date cumulative facts (Q1, 6-mo, 9-mo,
  FY) that we difference into quarters; (3) only annual + some interims. We
  prefer a directly-filed discrete quarter; otherwise we derive it by
  differencing the YTD ladder (this is exactly the "annual - old quarters"
  rule for Q4 = FY - 9-mo). If four contiguous quarters cannot be tiled we
  fall back to annual + newest-YTD - prior-year-same-YTD, then to the bare
  annual when the newest data point is itself a fiscal-year end. If none of
  those anchors exist the TTM is returned as None with a stated reason — never
  a guess.

  Fiscal-year changes and 52/53-week years — nothing here assumes a
  December year-end or exactly-91-day quarters. Periods are classified by day
  span with tolerances (a 53-week year is ~371 days; a 14-week quarter ~98
  days), and contiguity is checked date-to-date, so a shifted or short
  (transition/stub) fiscal period is tolerated and, when it cannot tile,
  surfaced rather than mis-summed.

  Concept freshness — a company can migrate concepts over time (e.g. post
  ASC-606 `Revenues` goes stale and `RevenueFromContractWithCustomer...`
  takes over). `stitch_ttm_multi` runs the stitch for each candidate concept
  in a priority list and selects the result whose period end is the most
  recent, tie-broken by priority order, so we never stitch stale data when a
  fresher tag exists. A genuine value conflict between two tags at the same
  period end is surfaced, not averaged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable, Optional

# --- period-span classification tolerances (days) ---------------------------
# Deliberately wide enough for 52/53-week filers (13-week quarter = 91d,
# 14-week quarter = 98d; 52-week year = 364d, 53-week year = 371d) but tight
# enough not to collect a genuine stub/transition period as if it were a
# normal quarter (those are surfaced as 'other').
QUARTER_MIN, QUARTER_MAX = 80, 100
SEMI_MIN, SEMI_MAX = 165, 200
NINE_MIN, NINE_MAX = 260, 285
ANNUAL_MIN, ANNUAL_MAX = 340, 380

# TTM assembled from four tiled quarters must span roughly a year.
TTM_SPAN_MIN, TTM_SPAN_MAX = 350, 380

# Quarter-to-quarter contiguity: next quarter's start should land right after
# the previous quarter's end. Allow a few days of slack for period-boundary
# and 52/53-week drift, but not a whole missing quarter.
CONTIG_MIN_GAP, CONTIG_MAX_GAP = -3, 6

# Relative tolerance for flagging a direct-vs-derived quarter disagreement.
RECONCILE_REL_TOL = 0.005


def _parse_date(s: str) -> date:
    y, m, d = (int(x) for x in s.split("-"))
    return date(y, m, d)


@dataclass(frozen=True)
class Fact:
    """One normalized XBRL fact. `start` is None for instant (balance-sheet)
    facts. All provenance fields are kept so any downstream number is
    traceable to the exact filing that produced it."""

    concept: str
    taxonomy: str
    unit: str
    end: date
    val: float
    accn: str
    filed: date
    start: Optional[date] = None
    fy: Optional[int] = None
    fp: Optional[str] = None
    form: Optional[str] = None
    frame: Optional[str] = None

    @property
    def is_duration(self) -> bool:
        return self.start is not None

    @property
    def span_days(self) -> Optional[int]:
        if self.start is None:
            return None
        return (self.end - self.start).days


@dataclass
class RestatementRecord:
    concept: str
    start: Optional[date]
    end: date
    kept_val: float
    kept_accn: str
    kept_filed: date
    superseded_val: float
    superseded_accn: str
    superseded_filed: date


@dataclass
class DuplicateRecord:
    """Two different values for the same concept + (start, end) within the
    SAME accession — a true duplicate, surfaced never averaged."""

    concept: str
    start: Optional[date]
    end: date
    accn: str
    values: list[float]


@dataclass
class QuarterValue:
    end: date
    start: date
    val: float
    accn: str
    derivation: str  # 'direct' | 'ytd_diff'
    source_ends: list[date] = field(default_factory=list)  # cumulative ends differenced
    flags: list[str] = field(default_factory=list)


@dataclass
class AnnualValue:
    fy_end: date
    fy_start: date
    val: float
    accn: str
    filed: date
    fy: Optional[int] = None
    form: Optional[str] = None


@dataclass
class TTMResult:
    concept: Optional[str]
    unit: Optional[str]
    value: Optional[float]
    method: Optional[str]  # 'quarter_sum' | 'annual_plus_ytd' | 'annual_only' | None
    period_end: Optional[date]
    quarters: list[QuarterValue] = field(default_factory=list)
    accns: list[str] = field(default_factory=list)
    restatements: list[RestatementRecord] = field(default_factory=list)
    duplicates: list[DuplicateRecord] = field(default_factory=list)
    note: Optional[str] = None  # populated iff value is None (the reason)

    @property
    def ok(self) -> bool:
        return self.value is not None


@dataclass
class InstantValue:
    concept: Optional[str]
    unit: Optional[str]
    value: Optional[float]
    period_end: Optional[date]
    accn: Optional[str] = None
    restatements: list[RestatementRecord] = field(default_factory=list)
    duplicates: list[DuplicateRecord] = field(default_factory=list)
    note: Optional[str] = None
    stale: bool = False  # True iff a candidate was found but rejected as stale
                          # (see BALANCE_SHEET_STALENESS_DAYS / latest_instant)


# ---------------------------------------------------------------------------
# Fact extraction + de-duplication
# ---------------------------------------------------------------------------

# Only facts sourced from a periodic report are eligible for financial-
# statement stitching. `companyfacts` aggregates XBRL from EVERY filing type
# an issuer submits, including proxy statements (DEF 14A / DEFA14A), which
# since the SEC's pay-versus-performance rule carry tagged us-gaap figures
# — notably a "compensation actually paid" net-income-style fact — for
# periods that do NOT correspond to the issuer's financial statements.
#
# Left unfiltered, such a fact can win the freshest-period selection and be
# stitched into TTM net income, fabricating an absurdly low P/E on an
# otherwise ordinary company. Restricting extraction to periodic reports
# (and their amendments) removes that whole class of contamination at the
# source rather than trying to detect the resulting bad ratio downstream.
#
# 8-K is deliberately NOT included: earnings-release exhibits carry
# preliminary, often non-GAAP figures that a later 10-Q/10-K supersedes.
PERIODIC_REPORT_FORMS = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A"})

# Forms observed to carry us-gaap-tagged facts that are NOT financial
# statement figures. Facts from these are dropped and counted, so a name
# whose numbers changed because of this filter is auditable rather than
# silently different.
KNOWN_NON_STATEMENT_FORMS = frozenset(
    {"DEF 14A", "DEFA14A", "DEFM14A", "PRE 14A", "8-K", "8-K/A", "S-1", "S-4", "424B3"}
)


def is_periodic_report_form(form: Optional[str]) -> bool:
    """True iff `form` is a 10-K/10-Q (or amendment) — the only filing types
    whose XBRL facts are financial-statement figures.

    A fact with NO form recorded returns True: SEC's own `companyfacts`
    payloads occasionally omit `form`, and dropping those would discard
    legitimate statement data. Absence of evidence is not treated as
    evidence of contamination.
    """
    if form is None:
        return True
    return form.strip().upper() in {f.upper() for f in PERIODIC_REPORT_FORMS}


def extract_facts(
    companyfacts: dict,
    concept: str,
    taxonomy: str = "us-gaap",
    unit: Optional[str] = None,
    periodic_reports_only: bool = True,
) -> list[Fact]:
    """Pull all facts for one concept out of a companyfacts payload.

    If `unit` is None, every unit is included (callers that care about a
    specific unit, e.g. USD vs USD/shares, pass it explicitly). Missing
    concept or malformed entries yield an empty list rather than raising —
    absence is surfaced by the caller as a missing-tag data-quality note,
    not an exception that aborts a batch.

    `periodic_reports_only` (default True) drops facts sourced from anything
    other than a 10-K/10-Q or amendment — see PERIODIC_REPORT_FORMS for why
    this matters. Pass False only to inspect the unfiltered payload (e.g.
    diagnostics); the pipeline itself always filters.
    """
    facts_root = (companyfacts or {}).get("facts", {})
    tax = facts_root.get(taxonomy, {})
    concept_block = tax.get(concept)
    if not concept_block:
        return []
    out: list[Fact] = []
    for unit_name, arr in concept_block.get("units", {}).items():
        if unit is not None and unit_name != unit:
            continue
        for a in arr:
            try:
                end = _parse_date(a["end"])
                val = float(a["val"])
                filed = _parse_date(a["filed"]) if a.get("filed") else end
                start = _parse_date(a["start"]) if a.get("start") else None
            except (KeyError, ValueError, TypeError):
                # A single malformed fact is skipped, not fatal; the concept
                # can still resolve from its well-formed siblings.
                continue
            if periodic_reports_only and not is_periodic_report_form(a.get("form")):
                # Non-statement source (proxy statement, 8-K exhibit, etc.).
                continue
            out.append(
                Fact(
                    concept=concept,
                    taxonomy=taxonomy,
                    unit=unit_name,
                    end=end,
                    val=val,
                    accn=a.get("accn", ""),
                    filed=filed,
                    start=start,
                    fy=a.get("fy"),
                    fp=a.get("fp"),
                    form=a.get("form"),
                    frame=a.get("frame"),
                )
            )
    return out


def count_non_statement_facts(
    companyfacts: dict, concept: str, taxonomy: str = "us-gaap"
) -> dict[str, int]:
    """Count, per source form, the facts `extract_facts` filters out.

    Used for data-quality reporting: a name with a nonzero count here had
    non-financial-statement XBRL (typically proxy pay-versus-performance
    data) in its payload, which earlier revisions of this pipeline could
    have stitched into a real metric. Returns {} when nothing was dropped.
    """
    dropped: dict[str, int] = {}
    facts_root = (companyfacts or {}).get("facts", {})
    concept_block = facts_root.get(taxonomy, {}).get(concept)
    if not concept_block:
        return dropped
    for arr in concept_block.get("units", {}).values():
        for a in arr:
            form = a.get("form")
            if form is not None and not is_periodic_report_form(form):
                dropped[form] = dropped.get(form, 0) + 1
    return dropped


def dedup_prefer_latest_filed(
    facts: Iterable[Fact],
) -> tuple[list[Fact], list[RestatementRecord], list[DuplicateRecord]]:
    """Collapse to one fact per (start, end), keeping the most recently FILED.

    - Different values for the same (start, end) across different accessions
      => restatement: keep latest-filed, record the superseded one(s).
    - Different values for the same (start, end) within the SAME accession
      => true duplicate: surfaced, and the period is dropped for this concept
      (returned in neither the kept list) so nothing downstream silently uses
      an arbitrary one of two conflicting numbers.
    """
    by_period: dict[tuple, list[Fact]] = {}
    for f in facts:
        by_period.setdefault((f.start, f.end), []).append(f)

    kept: list[Fact] = []
    restatements: list[RestatementRecord] = []
    duplicates: list[DuplicateRecord] = []

    for (start, end), group in by_period.items():
        # same-accession conflicting values => duplicate
        by_accn: dict[str, set] = {}
        for f in group:
            by_accn.setdefault(f.accn, set()).add(round(f.val, 6))
        dup_accn = next((a for a, vals in by_accn.items() if len(vals) > 1), None)
        if dup_accn is not None:
            duplicates.append(
                DuplicateRecord(
                    concept=group[0].concept,
                    start=start,
                    end=end,
                    accn=dup_accn,
                    values=sorted(v for v in by_accn[dup_accn]),
                )
            )
            continue  # unresolved: do not emit a kept fact for this period

        winner = max(group, key=lambda f: (f.filed, f.accn))
        for f in group:
            if f.accn != winner.accn and round(f.val, 6) != round(winner.val, 6):
                restatements.append(
                    RestatementRecord(
                        concept=f.concept,
                        start=start,
                        end=end,
                        kept_val=winner.val,
                        kept_accn=winner.accn,
                        kept_filed=winner.filed,
                        superseded_val=f.val,
                        superseded_accn=f.accn,
                        superseded_filed=f.filed,
                    )
                )
        kept.append(winner)

    kept.sort(key=lambda f: (f.end, f.start or f.end))
    return kept, restatements, duplicates


def _span_class(f: Fact) -> str:
    s = f.span_days
    if s is None:
        return "instant"
    if QUARTER_MIN <= s <= QUARTER_MAX:
        return "quarter"
    if SEMI_MIN <= s <= SEMI_MAX:
        return "semi"
    if NINE_MIN <= s <= NINE_MAX:
        return "nine"
    if ANNUAL_MIN <= s <= ANNUAL_MAX:
        return "annual"
    return "other"


# ---------------------------------------------------------------------------
# Quarter derivation
# ---------------------------------------------------------------------------

def derive_quarters(facts: list[Fact]) -> tuple[dict[date, QuarterValue], list[str]]:
    """Build a map of {quarter_end: QuarterValue} from deduped duration facts.

    Direct discrete quarters win; gaps are filled by differencing each fiscal
    year's YTD ladder (facts sharing that year's start date). Any period that
    is neither a normal quarter nor part of a resolvable YTD ladder (e.g. a
    stub/transition period) is surfaced in the returned notes, never folded
    into a quarter silently.
    """
    notes: list[str] = []
    quarters: dict[date, QuarterValue] = {}

    # 1) direct discrete quarters
    for f in facts:
        if _span_class(f) == "quarter":
            quarters[f.end] = QuarterValue(
                end=f.end, start=f.start, val=f.val, accn=f.accn, derivation="direct"
            )

    # 2) YTD differencing, grouped by fiscal-year start
    by_fy_start: dict[date, list[Fact]] = {}
    for f in facts:
        cls = _span_class(f)
        if cls in ("quarter", "semi", "nine", "annual") and f.start is not None:
            by_fy_start.setdefault(f.start, []).append(f)

    for fy_start, group in by_fy_start.items():
        # cumulative ladder: one fact per end (already deduped), sorted
        ladder = sorted(group, key=lambda f: f.end)
        # only keep a monotonically-increasing-by-end unique ladder
        prev_end = None
        prev_val = 0.0
        for i, f in enumerate(ladder):
            if prev_end is not None and f.end <= prev_end:
                continue
            q_start = fy_start if i == 0 else prev_end + timedelta(days=1)
            q_val = f.val - prev_val
            q_span = (f.end - q_start).days
            if QUARTER_MIN <= q_span <= QUARTER_MAX:
                if f.end not in quarters:  # do not override a directly-filed quarter
                    quarters[f.end] = QuarterValue(
                        end=f.end,
                        start=q_start,
                        val=q_val,
                        accn=f.accn,
                        derivation="ytd_diff",
                        source_ends=[prev_end] if prev_end else [],
                    )
                else:
                    # cross-check direct vs derived; flag material disagreement
                    direct = quarters[f.end]
                    if direct.derivation == "direct" and _rel_diff(direct.val, q_val) > RECONCILE_REL_TOL:
                        direct.flags.append(
                            f"direct/ytd_diff mismatch: direct={direct.val} ytd_diff={q_val}"
                        )
            prev_end = f.end
            prev_val = f.val

    # 3) surface non-standard spans (stub/transition periods) that never tiled
    for f in facts:
        if _span_class(f) == "other":
            notes.append(
                f"non-standard period span {f.span_days}d "
                f"({f.start}->{f.end}) not tiled into a quarter"
            )
    return quarters, notes


def _rel_diff(a: float, b: float) -> float:
    denom = max(abs(a), abs(b), 1e-9)
    return abs(a - b) / denom


# ---------------------------------------------------------------------------
# TTM assembly
# ---------------------------------------------------------------------------

def _tile_trailing_four(quarters: dict[date, QuarterValue]) -> Optional[list[QuarterValue]]:
    """Return the 4 most-recent contiguous quarters (newest first) or None."""
    if not quarters:
        return None
    ends = sorted(quarters.keys(), reverse=True)
    latest = ends[0]
    chain = [quarters[latest]]
    while len(chain) < 4:
        need_end = chain[-1].start - timedelta(days=1)
        # find a quarter whose end lands just before the current chain's start
        cand = None
        for e in ends:
            gap = (chain[-1].start - e).days
            if CONTIG_MIN_GAP <= gap <= CONTIG_MAX_GAP and e < chain[-1].end:
                cand = quarters[e]
                break
        if cand is None:
            return None
        chain.append(cand)
    total_span = (chain[0].end - chain[-1].start).days
    if not (TTM_SPAN_MIN <= total_span <= TTM_SPAN_MAX):
        return None
    return chain


def _tile_four_ending_near(
    quarters: dict[date, QuarterValue], target_end: date, tolerance_days: int = 45
) -> Optional[list[QuarterValue]]:
    """Like `_tile_trailing_four`, but anchors the newest quarter to whichever
    quarter END is closest to `target_end` (within `tolerance_days`) instead of
    the globally latest quarter. Used to stitch a TTM window ending ~1 year
    before the current TTM's anchor, for YoY TTM growth (revenue_growth_ttm_yoy,
    2026-07-20 addition). Same contiguity/span checks as `_tile_trailing_four`
    — no fallback to annual+ytd or annual-only anchors here, since those are
    ambiguous a year back; if 4 contiguous quarters can't be tiled near the
    target, the caller reports the growth figure as undefined rather than
    guessing (house convention, see module docstring)."""
    if not quarters:
        return None
    ends = sorted(quarters.keys())
    candidates = [e for e in ends if abs((e - target_end).days) <= tolerance_days]
    if not candidates:
        return None
    anchor = min(candidates, key=lambda e: abs((e - target_end).days))
    chain = [quarters[anchor]]
    while len(chain) < 4:
        cand = None
        for e in ends:
            gap = (chain[-1].start - e).days
            if CONTIG_MIN_GAP <= gap <= CONTIG_MAX_GAP and e < chain[-1].end:
                cand = quarters[e]
                break
        if cand is None:
            return None
        chain.append(cand)
    total_span = (chain[0].end - chain[-1].start).days
    if not (TTM_SPAN_MIN <= total_span <= TTM_SPAN_MAX):
        return None
    return chain


def stitch_ttm_prior_year_multi(
    companyfacts: dict, concept_priority: list[str], unit: Optional[str] = None,
    taxonomy: str = "us-gaap", anchor_end: Optional[date] = None,
) -> TTMResult:
    """TTM stitched to end ~365 days before `anchor_end` (the current TTM
    figure's `period_end`), for YoY TTM growth metrics (revenue_growth_ttm_yoy,
    2026-07-20 addition). Mirrors `stitch_ttm_multi`'s freshest-covering-concept
    selection and restatement/duplicate handling, but quarter-tiling ONLY — no
    annual+ytd or annual-only fallback, since those anchors are ambiguous a
    year back. Returns value=None with a reason (never a guess) if no
    concept can tile 4 contiguous quarters ending near the target date, or if
    `anchor_end` is not given (current TTM itself undefined)."""
    if anchor_end is None:
        return TTMResult(concept=None, unit=unit, value=None, method=None, period_end=None,
                         note="no anchor period end given (current TTM undefined)")
    target = anchor_end - timedelta(days=365)
    results: list[tuple[int, TTMResult]] = []
    failures: list[str] = []
    for prio, concept in enumerate(concept_priority):
        facts = extract_facts(companyfacts, concept, taxonomy=taxonomy, unit=unit)
        duration = [f for f in facts if f.is_duration]
        kept, restatements, duplicates = dedup_prefer_latest_filed(duration)
        if not kept:
            continue
        quarters, _qnotes = derive_quarters(kept)
        chain = _tile_four_ending_near(quarters, target)
        if chain is None:
            failures.append(f"{concept}: could not tile 4 quarters ending near {target}")
            continue
        value = sum(q.val for q in chain)
        accns = sorted({q.accn for q in chain})
        results.append((prio, TTMResult(
            concept=concept, unit=unit, value=value, method="quarter_sum_prior_year",
            period_end=chain[0].end, quarters=list(chain), accns=accns,
            restatements=restatements, duplicates=duplicates,
        )))
    if not results:
        tried = ", ".join(concept_priority)
        reason = f"no candidate concept tiled a prior-year TTM near {target} (tried: {tried})"
        if failures:
            reason += "; " + "; ".join(failures[:3])
        return TTMResult(concept=None, unit=unit, value=None, method=None, period_end=None, note=reason)
    # closest period_end to target wins; tie -> earlier in priority list
    results.sort(key=lambda t: (abs((t[1].period_end - target).days), t[0]))
    return results[0][1]


def _annual_values(facts: list[Fact]) -> list[AnnualValue]:
    anns = [
        AnnualValue(
            fy_end=f.end, fy_start=f.start, val=f.val, accn=f.accn, filed=f.filed, fy=f.fy, form=f.form
        )
        for f in facts
        if _span_class(f) == "annual" and f.start is not None
    ]
    anns.sort(key=lambda a: a.fy_end)
    return anns


def _annual_plus_ytd(facts: list[Fact]) -> Optional[tuple[float, date, list[str], list[Fact]]]:
    """TTM = last full-year annual + newest interim YTD - prior-year same YTD.

    Returns (value, period_end, method_ends_desc, contributing_facts) or None.
    """
    annuals = _annual_values(facts)
    if not annuals:
        return None
    last_annual = annuals[-1]
    fye = last_annual.fy_end
    # interim cumulative facts inside the *new* fiscal year (end beyond fye)
    interims = [
        f for f in facts
        if f.start is not None and f.end > fye and _span_class(f) in ("quarter", "semi", "nine")
        and (f.end - f.start).days <= NINE_MAX and f.start > fye - timedelta(days=40)
    ]
    if not interims:
        return None
    ytd_new = max(interims, key=lambda f: f.end)
    new_span = (ytd_new.end - ytd_new.start).days
    # prior-year matching YTD: same span (+/-12d), end ~ one year earlier
    target_end = ytd_new.end - timedelta(days=365)
    candidates = [
        f for f in facts
        if f.start is not None and abs((f.end - f.start).days - new_span) <= 12
        and abs((f.end - target_end).days) <= 25
    ]
    if not candidates:
        return None
    ytd_prior = min(candidates, key=lambda f: abs((f.end - target_end).days))
    value = last_annual.val + ytd_new.val - ytd_prior.val
    contributing = [
        Fact(concept="_annual", taxonomy="", unit="", end=last_annual.fy_end, val=last_annual.val,
             accn=last_annual.accn, filed=last_annual.filed, start=last_annual.fy_start),
        ytd_new,
        ytd_prior,
    ]
    return value, ytd_new.end, [], contributing


def stitch_ttm(facts_raw: list[Fact], concept: Optional[str] = None, unit: Optional[str] = None) -> TTMResult:
    """Stitch one concept's duration facts into a TTM figure with provenance."""
    duration = [f for f in facts_raw if f.is_duration]
    concept = concept or (facts_raw[0].concept if facts_raw else None)
    unit = unit or (facts_raw[0].unit if facts_raw else None)

    kept, restatements, duplicates = dedup_prefer_latest_filed(duration)
    if not kept:
        return TTMResult(
            concept=concept, unit=unit, value=None, method=None, period_end=None,
            restatements=restatements, duplicates=duplicates,
            note="no usable duration facts" if not duplicates else "all periods unresolved (duplicate tags)",
        )

    quarters, qnotes = derive_quarters(kept)
    chain = _tile_trailing_four(quarters)
    if chain is not None:
        value = sum(q.val for q in chain)
        accns = sorted({q.accn for q in chain})
        return TTMResult(
            concept=concept, unit=unit, value=value, method="quarter_sum",
            period_end=chain[0].end, quarters=list(chain), accns=accns,
            restatements=restatements, duplicates=duplicates,
        )

    # fallback: annual + newest YTD - prior-year YTD
    apy = _annual_plus_ytd(kept)
    if apy is not None:
        value, period_end, _, contributing = apy
        accns = sorted({f.accn for f in contributing})
        return TTMResult(
            concept=concept, unit=unit, value=value, method="annual_plus_ytd",
            period_end=period_end, accns=accns,
            restatements=restatements, duplicates=duplicates,
            note="ttm via annual+ytd anchor (could not tile 4 discrete quarters)",
        )

    # fallback: bare annual when newest data point is a fiscal-year end
    annuals = _annual_values(kept)
    if annuals:
        last = annuals[-1]
        newest_end = max(f.end for f in kept)
        if last.fy_end >= newest_end - timedelta(days=5):
            return TTMResult(
                concept=concept, unit=unit, value=last.val, method="annual_only",
                period_end=last.fy_end, accns=[last.accn],
                restatements=restatements, duplicates=duplicates,
                note="ttm = latest annual (no newer interim periods filed)",
            )

    reason = "ttm_gap: could not tile 4 contiguous quarters nor anchor on annual+ytd"
    if qnotes:
        reason += "; " + "; ".join(qnotes[:3])
    return TTMResult(
        concept=concept, unit=unit, value=None, method=None, period_end=None,
        restatements=restatements, duplicates=duplicates, note=reason,
    )


def stitch_ttm_multi(
    companyfacts: dict, concept_priority: list[str], unit: Optional[str] = None,
    taxonomy: str = "us-gaap",
) -> TTMResult:
    """Stitch TTM using the freshest-covering concept from a priority list.

    Runs `stitch_ttm` for each candidate concept and selects the result whose
    `period_end` is newest (tie-broken by priority order). This defeats the
    stale-concept trap (post-ASC-606 migrations). If two concepts resolve to
    the SAME newest period end with materially different values, the conflict
    is recorded on the winning result's `note` (surfaced, never averaged).
    """
    results: list[tuple[int, TTMResult]] = []
    failures: list[TTMResult] = []
    for prio, concept in enumerate(concept_priority):
        facts = extract_facts(companyfacts, concept, taxonomy=taxonomy, unit=unit)
        if not facts:
            continue
        res = stitch_ttm(facts, concept=concept, unit=unit)
        if res.ok:
            results.append((prio, res))
        else:
            failures.append(res)
    if not results:
        # nothing resolved: return the most informative FAILED attempt so the
        # data-quality report still sees the duplicate tags / ttm_gap reason
        # (a generic "no concept" note would swallow them).
        if failures:
            def _diag_rank(r: TTMResult) -> int:
                if r.duplicates:
                    return 3
                if r.note and "ttm_gap" in r.note:
                    return 2
                return 1
            best_fail = max(failures, key=_diag_rank)
            tried = ", ".join(concept_priority)
            if best_fail.note and "tried:" not in best_fail.note:
                best_fail.note = f"{best_fail.note} (concepts tried: {tried})"
            return best_fail
        tried = ", ".join(concept_priority)
        return TTMResult(
            concept=None, unit=unit, value=None, method=None, period_end=None,
            note=f"no candidate concept resolved a TTM (tried: {tried})",
        )
    # newest period end wins; tie -> lower priority index (earlier in list)
    results.sort(key=lambda t: (t[1].period_end, -t[0]), reverse=True)
    best_prio, best = results[0]
    # cross-tag conflict check at the same period end
    for prio, res in results:
        if res is best:
            continue
        if res.period_end == best.period_end and _rel_diff(res.value, best.value) > RECONCILE_REL_TOL:
            note = (
                f"cross-tag conflict at {best.period_end}: "
                f"{best.concept}={best.value} vs {res.concept}={res.value} "
                f"(used {best.concept} by priority; surfaced, not averaged)"
            )
            best.note = (best.note + "; " + note) if best.note else note
    return best


# ---------------------------------------------------------------------------
# Instant (balance-sheet) facts
# ---------------------------------------------------------------------------

# Post-reconciliation amendment (2026-07-08, fix 2 / HAIN case): balance-sheet
# staleness guard. An instant fact (debt, cash, equity, ...) whose period_end
# is older than this many days relative to the name's latest filing period is
# too old to trust silently (a filer that stopped reporting a tag years ago —
# HAIN's `LongTermDebtNoncurrent` last filed 2023-06-30 vs a 2026-03-31
# 10-Q — produced an EV overstated ~$280M when used uncritically). 550 days
# (~18 months) comfortably exceeds one missed annual cycle while catching a
# genuinely abandoned tag.
BALANCE_SHEET_STALENESS_DAYS = 550


def latest_instant(
    companyfacts: dict, concept_priority: list[str], unit: Optional[str] = "USD",
    taxonomy: str = "us-gaap", as_of: Optional[date] = None,
    stale_reference: Optional[date] = None, stale_days: int = BALANCE_SHEET_STALENESS_DAYS,
) -> InstantValue:
    """Most recent instant fact (latest period end, latest filing) from the
    first priority concept that has data. Used for balance-sheet inputs to EV
    / net debt (debt, cash). Restatements at the chosen period are recorded.

    Staleness guard (fix 2): if `stale_reference` is given, a concept's
    candidate value is rejected (treated as if that concept had no data, so
    the NEXT concept in `concept_priority` is tried) when its period_end is
    more than `stale_days` days older than `stale_reference` (the name's
    latest filing period — typically the newest resolved core-input period
    end). If every candidate concept is stale, the function returns None with
    `stale=True` and a note — the instant is flagged and treated as UNKNOWN,
    never used silently.
    """
    stale_candidates: list[tuple[str, date]] = []
    for concept in concept_priority:
        facts = [f for f in extract_facts(companyfacts, concept, taxonomy=taxonomy, unit=unit)
                 if not f.is_duration]
        if as_of is not None:
            facts = [f for f in facts if f.end <= as_of]
        if not facts:
            continue
        kept, restatements, duplicates = dedup_prefer_latest_filed(facts)
        if not kept:
            continue
        latest_end = max(f.end for f in kept)
        if stale_reference is not None and (stale_reference - latest_end).days > stale_days:
            stale_candidates.append((concept, latest_end))
            continue
        chosen = max((f for f in kept if f.end == latest_end), key=lambda f: (f.filed, f.accn))
        rel = [r for r in restatements if r.end == latest_end]
        return InstantValue(
            concept=concept, unit=chosen.unit, value=chosen.val, period_end=latest_end,
            accn=chosen.accn, restatements=rel, duplicates=[d for d in duplicates if d.end == latest_end],
        )
    if stale_candidates:
        concept, latest_end = stale_candidates[0]
        age_days = (stale_reference - latest_end).days
        detail = "; ".join(f"{c}@{e} ({(stale_reference - e).days}d old)" for c, e in stale_candidates)
        return InstantValue(
            concept=None, unit=unit, value=None, period_end=None, stale=True,
            note=(f"all candidate concept(s) stale (>{stale_days}d vs latest filing period "
                  f"{stale_reference}): {detail} — treated as UNKNOWN, not used silently"),
        )
    return InstantValue(
        concept=None, unit=unit, value=None, period_end=None,
        note=f"no instant fact found (tried: {', '.join(concept_priority)})",
    )


def any_instant_ever_filed(
    companyfacts: dict, concept_priority: list[str], unit: Optional[str] = "USD",
    taxonomy: str = "us-gaap",
) -> bool:
    """True iff AT LEAST ONE instant fact exists under ANY of the given
    concepts, anywhere in the company's XBRL history — deliberately ignoring
    staleness and `as_of` filtering (fix 4 / A-DEBT2 needs "never filed",
    not "not currently resolvable"). Used to distinguish a name that has
    simply never carried the concept (e.g. DEMO — genuinely debt-free) from one
    whose tag merely went stale (e.g. HAIN, handled by the staleness guard,
    fix 2) or is temporarily missing for another reason."""
    for concept in concept_priority:
        facts = [f for f in extract_facts(companyfacts, concept, taxonomy=taxonomy, unit=unit)
                 if not f.is_duration]
        if facts:
            return True
    return False


# ---------------------------------------------------------------------------
# Annual history (5 fiscal years) for stability metrics
# ---------------------------------------------------------------------------

def annual_history(
    companyfacts: dict, concept_priority: list[str], n_years: int = 5,
    unit: Optional[str] = "USD", taxonomy: str = "us-gaap",
) -> list[AnnualValue]:
    """Up to `n_years` most-recent full fiscal-year values (one per FY end),
    de-duplicated with restatement preference, freshest concept per year.

    Concept is chosen per fiscal-year end (not once globally) so a mid-history
    concept migration still yields a continuous series.
    """
    by_fye: dict[date, tuple[int, AnnualValue]] = {}
    for prio, concept in enumerate(concept_priority):
        facts = extract_facts(companyfacts, concept, taxonomy=taxonomy, unit=unit)
        kept, _, _ = dedup_prefer_latest_filed([f for f in facts if f.is_duration])
        for a in _annual_values(kept):
            existing = by_fye.get(a.fy_end)
            if existing is None or prio < existing[0]:
                by_fye[a.fy_end] = (prio, a)
    series = [av for _, av in by_fye.values()]
    series.sort(key=lambda a: a.fy_end, reverse=True)
    return series[:n_years]


# ---------------------------------------------------------------------------
# dei shares outstanding (RESCUE-set market cap input)
# ---------------------------------------------------------------------------

@dataclass
class SharesFromFacts:
    shares: Optional[float]
    as_of: Optional[date]
    accn: Optional[str]
    is_multi_class: bool = False
    class_count: int = 1
    note: Optional[str] = None


def extract_shares_outstanding(companyfacts: dict) -> SharesFromFacts:
    """Sum dei:EntityCommonStockSharesOutstanding across share classes as of
    the most recent cover-page date (methodology.md WP-3 rescue-set task).

    Multi-class issuers report one cover-page fact per class; in companyfacts
    these appear as multiple facts sharing the most-recent `end`. We sum them
    and flag multi-class (mirrors src/market/shares.py's frames-based summing,
    so a name rescued here is measured the same way as a tier-a name). We take
    the classes from the single most-recent filing (max filed) to avoid mixing
    a restated class count across filings.
    """
    facts = extract_facts(companyfacts, "EntityCommonStockSharesOutstanding",
                          taxonomy="dei", unit="shares")
    if not facts:
        return SharesFromFacts(None, None, None, note="dei:EntityCommonStockSharesOutstanding absent")
    latest_end = max(f.end for f in facts)
    at_latest = [f for f in facts if f.end == latest_end]
    # keep only the most-recently-filed accession's class facts at that date
    top_accn = max(at_latest, key=lambda f: (f.filed, f.accn)).accn
    classes = [f for f in at_latest if f.accn == top_accn]
    total = sum(f.val for f in classes)
    return SharesFromFacts(
        shares=total, as_of=latest_end, accn=top_accn,
        is_multi_class=len(classes) > 1, class_count=len(classes),
        note=("summed %d share classes" % len(classes)) if len(classes) > 1 else None,
    )
