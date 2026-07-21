"""Config-driven exclusion engine for universe assembly (methodology.md D9).

DIVISION OF LABOR: every threshold/policy value used here is read from
config/thresholds.yaml (via src.config.load_thresholds) or passed in
explicitly by the caller from that same config. No threshold is hardcoded
or chosen in this module — see methodology.md §1 "Division of labor" and the
WP-2/WP-2b kickoff's hard rule. If a config key this module needs is
missing, that is a configuration error to raise loudly, not a default to
invent here.

WP-2b (D11 revision, 2026-07-08): the pipeline went fully vendor-free.
Two mechanical changes to how these exclusions are detected (NOT to what
gets excluded, or to the D9 policy itself):
  - ETF/fund exclusion uses no vendor flag. It is now SIC 6726 (already an
    exclusion category, see reits_bdcs below) PLUS a new filer-history
    check (new stage `filer_type`): a row with no 10-K/
    10-Q filed in the last 18 months is excluded as a non-operating-company
    filer (this is how funds/trusts filing N-CSR/N-Q instead of 10-K/10-Q
    get caught, and it also catches most trusts, per WP-2b spec item 5).
  - ADR/FPI exclusion no longer has an isAdr-flag path. The 20-F/40-F
    EDGAR filing-history path (already built in WP-2) is now the SOLE
    mechanism — see LIMITATIONS.md for the resulting precision change
    (some FPIs that don't file 20-F/40-F, if any exist, would no longer be
    caught by a second signal; this is expected to be rare/none in
    practice since 20-F/40-F is close to definitional for FPI status).

Exclusion order (documented, applied top-to-bottom, first rule that fires
wins — exclusion_reason records only the first stage that excluded a row,
per WP-2/WP-2b spec):
  1. exchange        - not NYSE/NYSE American/Nasdaq, or not common stock
                        (ticker-class heuristic only; ETF/fund flag check
                        moved to stage 6, filer_type, since there's no
                        vendor flag anymore — see filer_type below)
  2. financials       - SIC 6000-6499
  3. reits_bdcs       - SIC 6500-6599, 6798 (REITs) or SIC 6726 (BDCs/inv. offices)
  4. spacs_shells     - SIC 6770
  5. adrs_fpis        - 20-F/40-F in recent EDGAR form history (sole mechanism, WP-2b)
  6. filer_type       - no 10-K/10-Q filed in the last 18 months (non-operating
                        filer: funds/trusts file N-CSR/N-Q instead; WP-2b)
  7. market_cap       - outside config market_cap.floor_usd..ceiling_usd band
                        (now computed from XBRL frames shares x yfinance/Stooq
                        price, src/market/ — computed, not vendor-supplied)

SIC -> category map (also recorded in methodology.md):
  6000-6499  financials (banks, credit, other depository/non-depository institutions)
  6500-6599  real estate (incl. REITs)
  6726       investment offices / BDCs
  6770       blank checks (SPACs/shells)
  6798       REITs (explicit SIC, sits above the 6500-6599 range numerically
             but is a REIT by definition, hence called out separately)

Row-level dual-class / OTC-uplisted policy (a judgment call for whoever runs its, 2026-07-08, not
config dials because they are not in config/thresholds.yaml D1-D9 and do not
change per-run):
  - Dual-class share tickers: each ticker/CIK-linked class that independently
    clears the exchange+cap filters is kept as its own row. No collapsing to
    "one row per company" — a company with two listed classes can appear
    twice in universe.csv.
  - OTC-uplisted names: included if the exchange field currently reads
    NYSE/NYSE American/Nasdaq, regardless of how recently the name uplisted.
    No minimum time-on-exchange filter (would require a new config dial,
    out of scope per division of labor).

Filer-history lookback window (WP-2b, stage `filer_type`): 18 months is a
hardcoded, documented constant here — not a config/thresholds.yaml dial.
It is a mechanical fact about how the operating-vs-fund filer check is
performed (same category as the SIC range boundaries above, which are also
constants, not dials), not a D1-D9 screening threshold an operator would want to
re-tune per run. See `FILER_HISTORY_LOOKBACK_MONTHS` below.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

VALID_EXCHANGES = frozenset({"NYSE", "NYSE American", "NASDAQ", "Nasdaq"})

# WP-2b filer-history ETF/fund exclusion (spec item 5): a row with no
# qualifying operating-company filing (10-K/10-K-A/10-Q/10-Q-A, see
# src/universe/sic_lookup.py's OPERATING_COMPANY_FORM_TYPES) in this many
# months is treated as a non-operating-company filer and excluded.
FILER_HISTORY_LOOKBACK_MONTHS = 18

# --- SIC ranges (documented above and in methodology.md) --------------------
FINANCIALS_SIC_RANGE = (6000, 6499)
REITS_REAL_ESTATE_SIC_RANGE = (6500, 6599)
REITS_EXPLICIT_SIC = {6798}
BDC_INVESTMENT_OFFICE_SIC = {6726}
SPAC_SHELL_SIC = {6770}

# --- Ticker-class heuristics for non-common-stock instruments ---------------
# The SIC 6726 + filer-history checks (stages 3 and 6) catch most ETFs/funds
# directly. What they don't reliably catch is single-issuer non-common share
# classes (units, warrants, preferreds) that still show up as ordinary
# equity symbols and may well have normal 10-K/10-Q filing histories. These
# trade under suffix/naming conventions that are industry-standard but NOT
# universal across every data vendor, so they are treated as a heuristic
# (documented here, applied narrowly) rather than an authoritative flag:
#
#   Warrants:   ticker ends in "W" or "WS" preceded by a separator, or
#               contains ".WS"/"-WS"/"/WS"; company name contains "warrant".
#   Units:      ticker ends in "U" preceded by a separator (".U"/"-U"/"/U"),
#               or company name contains " unit" / "units".
#   Preferreds: ticker contains a preferred-series marker: ".PR", "-PR",
#               "/PR", or a bare trailing letter after "PR" (e.g. "-PRA");
#               company name contains "preferred" or "% cum" (cumulative
#               preferred coupon notation).
#
# These are intentionally conservative (pattern must be a clearly-delimited
# suffix, not a substring anywhere) to avoid false-positive excluding a
# genuine common-stock ticker that happens to end in a letter used above
# (e.g. "U" as in "UUUU" is NOT touched; only delimited suffixes match).
_WARRANT_TICKER_RE = re.compile(r"[.\-/]WS?$", re.IGNORECASE)
_UNIT_TICKER_RE = re.compile(r"[.\-/]U$", re.IGNORECASE)
_PREFERRED_TICKER_RE = re.compile(r"[.\-/]PR[A-Z]?$", re.IGNORECASE)

_WARRANT_NAME_RE = re.compile(r"\bwarrants?\b", re.IGNORECASE)
_UNIT_NAME_RE = re.compile(r"\bunits?\b", re.IGNORECASE)
_PREFERRED_NAME_RE = re.compile(r"\bpreferred\b|%\s*cum", re.IGNORECASE)


def is_non_common_by_heuristic(ticker: str, company_name: str | None) -> str | None:
    """Return a short reason string if ticker/name heuristics suggest this
    is a unit, warrant, or preferred rather than common stock; else None.

    Heuristic, documented above — not an authoritative source. Applied only
    as a supplement to the SIC 6726 + filer-history checks (which cover
    ETFs/funds directly), per WP-2 spec item 4a's "ticker-class heuristics —
    document the heuristics" instruction.
    """
    name = company_name or ""
    if _WARRANT_TICKER_RE.search(ticker) or _WARRANT_NAME_RE.search(name):
        return "warrant (ticker/name heuristic)"
    if _UNIT_TICKER_RE.search(ticker) or _UNIT_NAME_RE.search(name):
        return "unit (ticker/name heuristic)"
    if _PREFERRED_TICKER_RE.search(ticker) or _PREFERRED_NAME_RE.search(name):
        return "preferred (ticker/name heuristic)"
    return None


@dataclass
class UniverseRow:
    """One candidate issuer as it flows through the exclusion pipeline.

    Mutable by design (excluded/exclusion_reason are set in place as the
    row passes through each stage) — the pipeline is a straight-line pass
    over a list of these, one stage at a time, per the documented order.

    WP-2b: no `is_etf`/`is_fund`/`is_adr` vendor flags are consulted.
    `files_20f_or_40f` stays (now the sole ADR/FPI signal). New:
    `has_recent_operating_filing` (filer_type stage input) and
    `is_multi_class_shares` (surfaced from src/market/shares.py, not a
    pipeline decision — informational).
    """

    ticker: str
    cik: str
    name: str | None
    exchange: str | None
    sic: str | None
    market_cap: float | None
    as_of: str
    files_20f_or_40f: bool = False
    has_recent_operating_filing: bool | None = None  # None = could not be evaluated
    is_multi_class_shares: bool = False
    shares_frame_used: str | None = None
    price_source: str | None = None
    price_as_of: str | None = None
    sic_unknown: bool = False  # data-quality flag, distinct from "excluded"
    excluded: bool = False
    exclusion_reason: str | None = None
    exclusion_stage: str | None = None
    notes: list[str] = field(default_factory=list)

    def exclude(self, stage: str, reason: str) -> None:
        # First rule that fires wins (spec item 5): once excluded, later
        # stages must not overwrite the reason.
        if self.excluded:
            return
        self.excluded = True
        self.exclusion_stage = stage
        self.exclusion_reason = reason

    def to_dict(self) -> dict:
        return {
            "ticker": self.ticker,
            "cik": self.cik,
            "name": self.name,
            "exchange": self.exchange,
            "sic": self.sic,
            "market_cap": self.market_cap,
            "as_of": self.as_of,
            "excluded": self.excluded,
            "exclusion_reason": self.exclusion_reason,
            "is_multi_class_shares": self.is_multi_class_shares,
            "shares_frame_used": self.shares_frame_used,
            "price_source": self.price_source,
            "price_as_of": self.price_as_of,
        }


@dataclass
class FunnelStage:
    stage: str
    excluded_this_stage: int
    remaining_after_stage: int


@dataclass
class ExclusionResult:
    rows: list[UniverseRow]
    funnel: list[FunnelStage]
    data_quality_notes: list[str]

    def surviving(self) -> list[UniverseRow]:
        return [r for r in self.rows if not r.excluded]


def _sic_int(sic: str | None) -> int | None:
    if sic is None:
        return None
    try:
        return int(sic)
    except (TypeError, ValueError):
        return None


def _classify_sic(sic_val: int) -> str | None:
    """Map a SIC code to an exclusion category per the documented ranges.
    Returns None if the SIC doesn't fall in any excluded category (i.e. the
    row survives the SIC-based stages)."""
    lo, hi = FINANCIALS_SIC_RANGE
    if lo <= sic_val <= hi:
        return "financials"
    if sic_val in SPAC_SHELL_SIC:
        return "spacs_shells"
    if sic_val in BDC_INVESTMENT_OFFICE_SIC:
        return "reits_bdcs"
    lo, hi = REITS_REAL_ESTATE_SIC_RANGE
    if lo <= sic_val <= hi or sic_val in REITS_EXPLICIT_SIC:
        return "reits_bdcs"
    return None


def run_pre_market_exclusions(
    rows: list[UniverseRow],
    config: dict,
) -> ExclusionResult:
    """Apply stages 1-6 (exchange through filer_type) — every stage that
    does NOT depend on market_cap. Split out from the market_cap stage
    (run_market_cap_exclusion, below) so build.py can run this first, fetch
    shares/price ONLY for the survivors, then apply the market_cap stage
    separately — never running the SIC/ADR/filer-type stages twice over the
    same row list (which would double-append data-quality notes to
    already-surviving rows). See run_exclusions() for the single-call
    convenience wrapper used by tests that already have market_cap populated
    upfront.

    `config` is expected to be the dict returned by src.config.load_thresholds()
    (or an explicit variant) — every policy toggle and numeric bound used
    here is read from it. Raises KeyError loudly if a required config
    section is missing rather than silently defaulting, per the
    no-hardcoded-thresholds rule.
    """
    exclusions_cfg = config["exclusions"]

    data_quality_notes: list[str] = []
    funnel: list[FunnelStage] = []
    remaining = len(rows)

    def record_stage(stage_name: str, newly_excluded: int) -> None:
        nonlocal remaining
        remaining -= newly_excluded
        funnel.append(
            FunnelStage(
                stage=stage_name,
                excluded_this_stage=newly_excluded,
                remaining_after_stage=remaining,
            )
        )

    # --- Stage 0: starting universe (recorded so funnel shows the pre-filter count) ---
    funnel.append(FunnelStage(stage="starting_universe", excluded_this_stage=0, remaining_after_stage=remaining))

    # --- Stage 1: exchange + common-stock-only -------------------------------
    # WP-2b: no vendor ETF/fund flag is consulted. ETF/fund exclusion is now
    # handled by SIC 6726 (stage 3, reits_bdcs, unchanged) PLUS the new
    # filer_type stage below (stage 6) — not here. This stage keeps only
    # the exchange check and the ticker-class heuristic (units/warrants/
    # preferreds), neither of which depends on a vendor.
    newly = 0
    for row in rows:
        if row.excluded:
            continue
        if row.exchange not in VALID_EXCHANGES:
            row.exclude("exchange", f"exchange not in allowed set: {row.exchange!r}")
            newly += 1
            continue
        heuristic_reason = is_non_common_by_heuristic(row.ticker, row.name)
        if heuristic_reason is not None:
            row.exclude("exchange", f"non-common-stock heuristic: {heuristic_reason}")
            newly += 1
    record_stage("exchange", newly)

    # --- Stage 2: financials (SIC 6000-6499) ---------------------------------
    newly = 0
    if exclusions_cfg["financials"]:
        for row in rows:
            if row.excluded:
                continue
            sic_val = _sic_int(row.sic)
            if sic_val is None:
                continue  # unknown SIC handled in stage after all SIC stages
            lo, hi = FINANCIALS_SIC_RANGE
            if lo <= sic_val <= hi:
                row.exclude("financials", f"SIC {sic_val} in financials range {lo}-{hi}")
                newly += 1
    record_stage("financials", newly)

    # --- Stage 3: REITs/real estate/BDCs (SIC 6500-6599, 6798, 6726) --------
    newly = 0
    if exclusions_cfg["reits_bdcs"]:
        for row in rows:
            if row.excluded:
                continue
            sic_val = _sic_int(row.sic)
            if sic_val is None:
                continue
            lo, hi = REITS_REAL_ESTATE_SIC_RANGE
            if lo <= sic_val <= hi or sic_val in REITS_EXPLICIT_SIC:
                row.exclude("reits_bdcs", f"SIC {sic_val} is REIT/real-estate")
                newly += 1
            elif sic_val in BDC_INVESTMENT_OFFICE_SIC:
                row.exclude("reits_bdcs", f"SIC {sic_val} is investment office/BDC")
                newly += 1
    record_stage("reits_bdcs", newly)

    # --- Stage 4: SPACs/shells (SIC 6770) ------------------------------------
    newly = 0
    if exclusions_cfg["spacs_shells"]:
        for row in rows:
            if row.excluded:
                continue
            sic_val = _sic_int(row.sic)
            if sic_val is None:
                continue
            if sic_val in SPAC_SHELL_SIC:
                row.exclude("spacs_shells", f"SIC {sic_val} is blank-check/SPAC")
                newly += 1
    record_stage("spacs_shells", newly)

    # --- Data-quality stage: unknown SIC, surfaced not silently kept/dropped ---
    unknown_sic_survivors = [
        row for row in rows if not row.excluded and _sic_int(row.sic) is None
    ]
    for row in unknown_sic_survivors:
        row.sic_unknown = True
        row.notes.append(
            "SIC unknown/unfiled: financials/REIT/BDC/SPAC SIC-based exclusions "
            "could not be evaluated for this row. Not excluded on this basis "
            "alone (per D9/data-quality policy: never silently drop on missing "
            "data) — surfaced here for manual review."
        )
    if unknown_sic_survivors:
        data_quality_notes.append(
            f"{len(unknown_sic_survivors)} surviving row(s) have unknown/unfiled "
            f"SIC and could not be evaluated against the financials/REIT/BDC/SPAC "
            f"SIC filters: "
            + ", ".join(r.ticker for r in unknown_sic_survivors)
        )

    # --- Stage 5: ADRs/FPIs ---------------------------------------------------
    # WP-2b: 20-F/40-F EDGAR filing history is now the SOLE mechanism (the
    # 20-F/40-F history is the sole signal — see LIMITATIONS.md for the precision
    # change this implies).
    newly = 0
    if exclusions_cfg["adrs_fpis"]:
        for row in rows:
            if row.excluded:
                continue
            if row.files_20f_or_40f:
                row.exclude("adrs_fpis", "20-F/40-F present in recent EDGAR form history")
                newly += 1
    record_stage("adrs_fpis", newly)

    # --- Stage 6: filer-type (non-operating-company filer exclusion, WP-2b) ---
    # Stands in for a vendor fund flag. A row with no 10-K/10-K-A/10-Q/
    # 10-Q-A filed in the last FILER_HISTORY_LOOKBACK_MONTHS months is
    # treated as a fund/trust (which file N-CSR/N-Q instead) rather than an
    # operating company, and excluded. `has_recent_operating_filing` is set
    # by the caller (build.py) from IssuerSubmissionInfo.
    # has_recent_operating_filing=None means "could not be evaluated" (e.g.
    # missing/malformed filing-date history) — per the project's standing
    # rule, that is surfaced as a data-quality note, never excluded on
    # missing data alone.
    newly = 0
    if exclusions_cfg["filer_type_operating_company"]:
        for row in rows:
            if row.excluded:
                continue
            if row.has_recent_operating_filing is False:
                row.exclude(
                    "filer_type",
                    f"no 10-K/10-Q filed in the last {FILER_HISTORY_LOOKBACK_MONTHS} months "
                    f"(non-operating-company filer: fund/trust pattern)",
                )
                newly += 1
            elif row.has_recent_operating_filing is None:
                row.notes.append(
                    "filer-history operating-company check could not be evaluated "
                    "(missing/malformed filing-date history); surfaced, not excluded "
                    "on this basis alone."
                )
                data_quality_notes.append(
                    f"{row.ticker}: filer-history operating-company check not evaluated "
                    f"(missing/malformed filing-date history)"
                )
    record_stage("filer_type", newly)

    return ExclusionResult(rows=rows, funnel=funnel, data_quality_notes=data_quality_notes)


def run_market_cap_exclusion(
    rows: list[UniverseRow],
    config: dict,
    starting_funnel: list[FunnelStage] | None = None,
) -> ExclusionResult:
    """Apply stage 7 (market-cap band) only. Split from
    run_pre_market_exclusions() so build.py can fetch shares/price for only
    the pre-market survivors, populate row.market_cap, and then run this
    stage exactly once over the full row list (already-excluded rows are
    skipped as usual — this does not re-derive or overwrite their exclusion
    reason, first-rule-wins per the module-level policy).

    `starting_funnel` lets the caller chain this stage's FunnelStage onto
    the pre-market pass's funnel list so the final funnel summary reads as
    one continuous pipeline (stages 1-7) rather than two disjoint funnels.
    If omitted, a fresh single-stage funnel is returned instead.
    """
    cap_cfg = config["market_cap"]
    floor = cap_cfg["floor_usd"]
    ceiling = cap_cfg["ceiling_usd"]

    data_quality_notes: list[str] = []
    funnel: list[FunnelStage] = list(starting_funnel) if starting_funnel else []
    remaining = sum(1 for r in rows if not r.excluded)

    newly = 0
    for row in rows:
        if row.excluded:
            continue
        if row.market_cap is None:
            row.notes.append(
                "market_cap missing: cannot evaluate cap-band gate; surfaced, "
                "not excluded on this basis alone."
            )
            data_quality_notes.append(f"{row.ticker}: market_cap missing, cap-band gate not evaluated")
            continue
        # Inclusive band per D1 ("$100M-$500M"); edges belong IN the band —
        # exactly floor or exactly ceiling passes (tests/test_exclusions.py
        # pins this at the exact boundary values).
        if row.market_cap < floor or row.market_cap > ceiling:
            row.exclude(
                "market_cap",
                f"market_cap {row.market_cap:,.0f} outside band [{floor:,.0f}, {ceiling:,.0f}]",
            )
            newly += 1
    remaining -= newly
    funnel.append(FunnelStage(stage="market_cap", excluded_this_stage=newly, remaining_after_stage=remaining))

    if row_multi_class_notes := [r.ticker for r in rows if not r.excluded and r.is_multi_class_shares]:
        data_quality_notes.append(
            f"{len(row_multi_class_notes)} surviving row(s) are multi-class filers "
            f"(shares outstanding summed across cover-page share classes): "
            + ", ".join(row_multi_class_notes)
        )

    return ExclusionResult(rows=rows, funnel=funnel, data_quality_notes=data_quality_notes)


def run_exclusions(
    rows: list[UniverseRow],
    config: dict,
) -> ExclusionResult:
    """Convenience wrapper: run ALL stages (1-7) in one call, for callers
    that already have market_cap populated on every row up front — this is
    the shape most of tests/test_exclusions.py uses (rows constructed with
    an explicit market_cap kwarg). build.py does NOT use this wrapper for
    the live pipeline (it needs the two-phase split so shares/price are
    only fetched for pre-market survivors) — see run_pre_market_exclusions()
    and run_market_cap_exclusion() above, and build.py's build_universe().
    """
    pre_market = run_pre_market_exclusions(rows, config)
    post_market = run_market_cap_exclusion(rows, config, starting_funnel=pre_market.funnel)
    combined_notes = pre_market.data_quality_notes + post_market.data_quality_notes
    return ExclusionResult(rows=rows, funnel=post_market.funnel, data_quality_notes=combined_notes)
