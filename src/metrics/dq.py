"""Per-name data-quality report (methodology.md WP-3 item 3).

Fail-loudly discipline: a name whose core inputs are unresolvable gets
metrics=null + a stated reason, never a guess. Everything ambiguous —
missing tags, duplicate (same-accession conflicting) tags, TTM gaps,
restatements applied, D3 gross-margin fallbacks, non-standard/stub periods,
cross-tag conflicts, and undefined metrics — is surfaced here so the
maintainer can see exactly what the pipeline could and could not resolve.
This module reports; it does not decide anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from src.fundamentals import ttm as T
from src.metrics.library import MetricSet, FundamentalBundle


@dataclass
class DQReport:
    ticker: str
    cik: str
    tier: str
    core_ok: bool
    core_missing: list[str] = field(default_factory=list)
    missing_tags: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    restatements: list[str] = field(default_factory=list)
    ttm_gaps: list[str] = field(default_factory=list)
    fallbacks: list[str] = field(default_factory=list)
    stale_inputs: list[str] = field(default_factory=list)
    undefined_metrics: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return self.core_ok and not (
            self.duplicates or self.ttm_gaps or self.missing_tags
        )


_LINE_ITEMS = [
    ("revenue", "revenue"), ("cost_of_revenue", "cost_of_revenue"),
    ("gross_profit", "gross_profit"), ("net_income", "net_income"),
    ("diluted_eps", "diluted_eps"), ("cfo", "cfo"), ("capex", "capex"),
    ("operating_income", "operating_income(EBIT)"), ("depr_amort", "depr_amort"),
    ("interest_expense", "interest_expense"), ("income_tax", "income_tax"),
    ("pretax_income", "pretax_income"),
]
_INSTANTS = [
    ("debt_lt_noncurrent", "LT debt noncurrent"), ("debt_lt_current", "LT debt current"),
    ("debt_shortterm", "short-term borrowings"), ("cash", "cash & equivalents"),
    ("equity", "stockholders equity"),
]


def build_dq(ms: MetricSet) -> DQReport:
    b = ms.bundle
    r = DQReport(ticker=ms.ticker, cik=ms.cik, tier=ms.tier,
                 core_ok=ms.core_ok, core_missing=list(ms.core_missing))
    if ms.note:
        r.notes.append(ms.note)

    # anchor period = newest of the resolved core inputs; a contributing line
    # item whose period end lags the anchor by a lot is stale (e.g. a tag the
    # filer stopped reporting) and combining it into a TTM ratio is surfaced,
    # not hidden.
    anchor_ends = [res.period_end for res in (b.revenue, b.net_income, b.cfo)
                   if res.ok and res.period_end]
    anchor = max(anchor_ends) if anchor_ends else None
    STALE_DAYS = 120

    # walk every stitched TTM line item
    for attr, label in _LINE_ITEMS:
        res: T.TTMResult = getattr(b, attr)
        if res.ok and res.period_end and anchor and (anchor - res.period_end).days > STALE_DAYS:
            r.stale_inputs.append(
                f"{label}: period_end {res.period_end} lags primary period {anchor} by "
                f"{(anchor - res.period_end).days} days (tag {res.concept} likely no longer filed)"
            )
        if not res.ok:
            if res.note and "no candidate concept" in res.note:
                r.missing_tags.append(f"{label}: {res.note}")
            elif res.note and "ttm_gap" in res.note:
                r.ttm_gaps.append(f"{label}: {res.note}")
            else:
                r.missing_tags.append(f"{label}: {res.note or 'unresolved'}")
        for d in res.duplicates:
            r.duplicates.append(
                f"{label} ({d.concept}) {d.start}->{d.end} accn={d.accn}: "
                f"conflicting values {d.values} (NOT averaged)"
            )
        for rs in res.restatements:
            r.restatements.append(
                f"{label} ({rs.concept}) {rs.start}->{rs.end}: used {rs.kept_val} "
                f"(accn {rs.kept_accn}, filed {rs.kept_filed}); superseded {rs.superseded_val} "
                f"(accn {rs.superseded_accn})"
            )
        if res.note and "annual" in res.note and res.ok:
            r.notes.append(f"{label}: {res.note}")
        if res.note and "cross-tag conflict" in (res.note or ""):
            r.duplicates.append(f"{label}: {res.note}")

    # instants
    for attr, label in _INSTANTS:
        iv: T.InstantValue = getattr(b, attr)
        for d in iv.duplicates:
            r.duplicates.append(f"{label} ({d.concept}) {d.end} accn={d.accn}: "
                                f"conflicting values {d.values} (NOT averaged)")
        for rs in iv.restatements:
            r.restatements.append(
                f"{label} ({rs.concept}) @{rs.end}: used {rs.kept_val} superseded {rs.superseded_val}")
        # Fix 2 (staleness guard, HAIN case): an instant whose only candidate
        # concept(s) were rejected as stale is surfaced here, not silently
        # dropped — the value is UNKNOWN, and the reason (which concept, how
        # stale) is on the record.
        if iv.stale:
            r.stale_inputs.append(f"{label}: {iv.note}")

    # D3 fallback + history coverage
    if b.gm_fallback_used:
        r.fallbacks.append("D3: gross margin uses Revenue - CostOfRevenue for >=1 year "
                           "(GrossProfit unfiled)")
    if len(b.gm_history) < 5:
        r.notes.append(f"GM history covers {len(b.gm_history)}/5 fiscal years")
    if len(b.fcf_history) < 5:
        r.notes.append(f"FCF history covers {len(b.fcf_history)}/5 fiscal years")

    # Fix 1 (interest sign normalization, HAIN case): surfaced unconditionally
    # so the hand-audit sees exactly when a credit-balance net-interest tag
    # was negated to expense convention.
    if b.interest_sign_normalized:
        r.notes.append(f"interest_expense: {b.interest_sign_note}")

    # Fix 4 (A-DEBT2, DEMO case): surfaced unconditionally (not just when it
    # changes a metric's flags) so the hand-audit always re-checks a
    # never-filed-debt determination, per the reconciliation record.
    if b.debt_never_filed:
        r.notes.append("total_debt: no_debt_tags_ever_filed — A-DEBT2 applied, total debt "
                       "treated as 0 (fix 4 / DEMO case; hand-audit should re-check)")

    # undefined metrics with reasons
    for name, met in ms.metrics.items():
        if not met.ok:
            r.undefined_metrics.append(f"{name}: {met.note}")
        for fl in met.flags:
            fl_l = fl.lower()
            if ("fallback" in fl_l or "not meaningful" in fl_l or "understate" in fl_l
                    or "no_debt_tags_ever_filed" in fl_l or "may include finance leases" in fl_l
                    or "sign normalized" in fl_l):
                r.notes.append(f"{name}: {fl}")
    return r


def render_markdown(r: DQReport) -> str:
    lines = [f"# Data-quality report — {r.ticker} (CIK {r.cik})", ""]
    lines.append(f"- Tier: **{r.tier}**")
    lines.append(f"- Core inputs resolved: **{'yes' if r.core_ok else 'NO'}**")
    if r.core_missing:
        lines.append(f"- Core inputs MISSING: {', '.join(r.core_missing)} "
                     f"→ metrics = null (no guess)")
    lines.append("")

    def section(title, items):
        lines.append(f"## {title} ({len(items)})")
        if items:
            for it in items:
                lines.append(f"- {it}")
        else:
            lines.append("- none")
        lines.append("")

    section("Missing tags", r.missing_tags)
    section("Ambiguous duplicate tags (surfaced, never averaged)", r.duplicates)
    section("TTM gaps", r.ttm_gaps)
    section("Stale inputs (period end lags primary; surfaced not hidden)", r.stale_inputs)
    section("Restatements applied (latest filing preferred)", r.restatements)
    section("D3 / fallbacks", r.fallbacks)
    section("Undefined metrics (recorded, not gated)", r.undefined_metrics)
    section("Other notes", r.notes)
    return "\n".join(lines)
