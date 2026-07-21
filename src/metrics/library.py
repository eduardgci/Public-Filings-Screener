"""Metric library: valuation / quality / leverage metrics from stitched TTM
fundamentals + the market layer (methodology.md WP-3 / Phase 1 row 1e).

DIVISION OF LABOR: this module computes metrics and attaches provenance. It
does NOT apply screen gates, score, rank, or judge a company. The only
threshold it reads is the D1 market-cap band, and only to finish universe
membership for the RESCUE set (tier-b names whose shares were missing from
XBRL frames) — the same band already applied to tier-a names in
universe.csv, i.e. universe assembly, not a screen gate. Every metric that is
undefined (e.g. P/E on non-positive EPS, D6) is RECORDED as undefined with a
reason; it is never silently dropped and never gates anything here.

Provenance: every Metric carries the us-gaap/dei tag(s), accession number(s),
and period end(s) that produced it, so a downstream reader can trace any
number back to a filing. Assumptions that could change a metric's value
(EBIT = operating income; total-debt tag set; EBITDA = EBIT + D&A; ROIC =
NOPAT at a stated tax rate over debt+equity-cash) are documented in
methodology.md and surfaced in the data-quality record.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from src.fundamentals import ttm as T
from src.metrics import tags

# ROIC tax assumption (methodology.md assumption A-ROIC). US federal statutory
# rate; deliberately a flat stated assumption, NOT a per-name effective rate,
# so ROIC is comparable across names at the screen stage. Effective tax rate
# is computed alongside as an informational field so it can be swapped in a
# later hand-audit. Overridable per call; NOT a config/threshold dial.
ASSUMED_TAX_RATE = 0.21


@dataclass
class Provenance:
    tags: list[str] = field(default_factory=list)
    accns: list[str] = field(default_factory=list)
    period_end: Optional[date] = None
    method: Optional[str] = None

    def merge(self, *others: "Provenance") -> "Provenance":
        tset, aset, ends = list(self.tags), list(self.accns), []
        if self.period_end:
            ends.append(self.period_end)
        for o in others:
            for t in o.tags:
                if t and t not in tset:
                    tset.append(t)
            for a in o.accns:
                if a and a not in aset:
                    aset.append(a)
            if o.period_end:
                ends.append(o.period_end)
        return Provenance(tags=tset, accns=aset, period_end=max(ends) if ends else None)


@dataclass
class Metric:
    name: str
    value: Optional[float]
    unit: str
    provenance: Provenance
    inputs: dict = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    note: Optional[str] = None  # populated iff value is None (the reason)

    @property
    def ok(self) -> bool:
        return self.value is not None


@dataclass
class MarketInput:
    ticker: str
    cik: str
    tier: str  # 'evaluated' (market_cap known) | 'rescue' (market_cap null)
    market_cap: Optional[float] = None
    price: Optional[float] = None
    price_as_of: Optional[str] = None
    price_source: Optional[str] = None
    shares: Optional[float] = None
    shares_source: Optional[str] = None  # 'universe_frames' | 'dei_companyfacts'
    is_multi_class: bool = False


def _prov(res) -> Provenance:
    """Provenance from a TTMResult or InstantValue."""
    if isinstance(res, T.TTMResult):
        return Provenance(tags=[res.concept] if res.concept else [], accns=list(res.accns),
                          period_end=res.period_end, method=res.method)
    if isinstance(res, T.InstantValue):
        return Provenance(tags=[res.concept] if res.concept else [],
                          accns=[res.accn] if res.accn else [], period_end=res.period_end)
    return Provenance()


# ---------------------------------------------------------------------------
# Fundamental bundle
# ---------------------------------------------------------------------------

@dataclass
class FundamentalBundle:
    """All stitched line items a name needs, with provenance and the raw
    ttm/instant result objects retained for the data-quality report."""

    revenue: T.TTMResult
    cost_of_revenue: T.TTMResult
    gross_profit: T.TTMResult
    net_income: T.TTMResult
    diluted_eps: T.TTMResult
    cfo: T.TTMResult
    capex: T.TTMResult
    operating_income: T.TTMResult
    depr_amort: T.TTMResult
    interest_expense: T.TTMResult
    income_tax: T.TTMResult
    pretax_income: T.TTMResult
    debt_lt_noncurrent: T.InstantValue
    debt_lt_current: T.InstantValue
    debt_shortterm: T.InstantValue
    debt_combined: T.InstantValue
    cash: T.InstantValue
    equity: T.InstantValue
    gm_history: list  # list[(fy_end, gm, is_fallback, rev_av, gp_or_cor_av)]
    fcf_history: list  # list[(fy_end, fcf, cfo_av, capex_av)]
    revenue_annual_history: list  # list[T.AnnualValue], newest first, up to 5 FYs
    revenue_prior_year: T.TTMResult  # TTM revenue ending ~365d before `revenue`'s period_end
    gm_fallback_used: bool = False
    # Post-reconciliation amendment (2026-07-08, fix 1 / HAIN case): set when
    # `interest_expense` was resolved by a credit-balance net-interest concept
    # (tags.INTEREST_CREDIT_BALANCE_CONCEPTS) and its filed value was negated
    # to expense convention. Carries the note for provenance/DQ surfacing.
    interest_sign_normalized: bool = False
    interest_sign_note: Optional[str] = None
    # Post-reconciliation amendment (2026-07-08, fix 4 / DEMO case, A-DEBT2):
    # set when no debt instant concept (tags.ALL_DEBT_CONCEPTS) has EVER been
    # filed anywhere in this name's companyfacts history (not merely "not
    # resolvable right now" — see T.any_instant_ever_filed). Consumed by
    # `total_debt()` to treat total debt = 0 instead of unknown.
    debt_never_filed: bool = False


def build_bundle(companyfacts: dict, as_of: Optional[date] = None) -> FundamentalBundle:
    rev = T.stitch_ttm_multi(companyfacts, tags.REVENUE, "USD")
    cor = T.stitch_ttm_multi(companyfacts, tags.COST_OF_REVENUE, "USD")
    gp = T.stitch_ttm_multi(companyfacts, tags.GROSS_PROFIT, "USD")
    ni = T.stitch_ttm_multi(companyfacts, tags.NET_INCOME, "USD")
    eps = T.stitch_ttm_multi(companyfacts, tags.DILUTED_EPS, "USD/shares")
    cfo = T.stitch_ttm_multi(companyfacts, tags.CFO, "USD")
    capex = T.stitch_ttm_multi(companyfacts, tags.CAPEX, "USD")
    opinc = T.stitch_ttm_multi(companyfacts, tags.OPERATING_INCOME, "USD")
    da = T.stitch_ttm_multi(companyfacts, tags.DEPR_AMORT, "USD")
    intexp = T.stitch_ttm_multi(companyfacts, tags.INTEREST_EXPENSE, "USD")
    tax = T.stitch_ttm_multi(companyfacts, tags.INCOME_TAX_EXPENSE, "USD")
    pretax = T.stitch_ttm_multi(companyfacts, tags.PRETAX_INCOME, "USD")

    # Fix 1 (HAIN): InterestIncomeExpenseNet / InterestExpenseNet are
    # credit-balance concepts — a filed net EXPENSE arrives as a NEGATIVE
    # value under XBRL sign convention (HAIN: -51,412 computed vs filed net
    # expense 51,253). Negate to expense convention ONLY when one of those
    # concepts is the one that actually won the interest-expense slot; pure
    # debit-balance expense tags (InterestExpense, InterestExpenseNonoperating,
    # InterestAndDebtExpense) are left unchanged.
    interest_sign_normalized = False
    interest_sign_note = None
    if intexp.ok and intexp.concept in tags.INTEREST_CREDIT_BALANCE_CONCEPTS:
        original = intexp.value
        intexp.value = -original
        interest_sign_normalized = True
        interest_sign_note = (
            f"net-of-interest-income; sign normalized ({intexp.concept} is credit-balance: "
            f"filed value {original:,.0f} negated to {intexp.value:,.0f} expense convention, "
            f"fix 1 / HAIN reconciliation case)"
        )

    # Staleness guard (fix 2, HAIN): balance-sheet instants are checked against
    # the newest resolved core-input period end (the name's latest filing
    # period) rather than a hypothetical `as_of` cutoff, so a tag a filer
    # stopped reporting years ago (HAIN LongTermDebtNoncurrent, last filed
    # 2023-06-30) is rejected in favor of a fresher fallback concept (or
    # flagged UNKNOWN if none exists) instead of silently overstating EV.
    stale_reference = as_of
    if stale_reference is None:
        anchor_ends = [res.period_end for res in (rev, ni, cfo, opinc) if res.ok and res.period_end]
        stale_reference = max(anchor_ends) if anchor_ends else None

    debt_nc = T.latest_instant(companyfacts, tags.DEBT_LONGTERM_NONCURRENT, "USD", as_of=as_of,
                               stale_reference=stale_reference)
    debt_c = T.latest_instant(companyfacts, tags.DEBT_LONGTERM_CURRENT, "USD", as_of=as_of,
                              stale_reference=stale_reference)
    debt_st = T.latest_instant(companyfacts, tags.DEBT_SHORTTERM, "USD", as_of=as_of,
                               stale_reference=stale_reference)
    debt_cmb = T.latest_instant(companyfacts, tags.DEBT_COMBINED, "USD", as_of=as_of,
                                stale_reference=stale_reference)
    cash = T.latest_instant(companyfacts, tags.CASH, "USD", as_of=as_of,
                            stale_reference=stale_reference)
    equity = T.latest_instant(companyfacts, tags.STOCKHOLDERS_EQUITY, "USD", as_of=as_of,
                              stale_reference=stale_reference)

    # A-DEBT2 (fix 4, DEMO case): "never filed" is checked against the RAW
    # companyfacts history (ignoring staleness/as_of), so it only fires for a
    # name that has genuinely never carried any debt-instrument concept —
    # never for a name whose tag merely went stale (that is fix 2's job).
    debt_never_filed = not T.any_instant_ever_filed(companyfacts, tags.ALL_DEBT_CONCEPTS, "USD")

    gm_hist, fcf_hist, fallback_used = _history(companyfacts)

    # Revenue-growth support (2026-07-20 addition): 5-FY annual series (reuses
    # the same annual_history() helper _history() already calls per-concept)
    # plus a TTM figure stitched to end ~1 year before the current TTM's
    # anchor, for revenue_growth_ttm_yoy / revenue_growth_fy_yoy.
    rev_annual_hist = T.annual_history(companyfacts, tags.REVENUE, 5, "USD")
    rev_prior_year = T.stitch_ttm_prior_year_multi(
        companyfacts, tags.REVENUE, "USD", anchor_end=rev.period_end)

    return FundamentalBundle(
        revenue=rev, cost_of_revenue=cor, gross_profit=gp, net_income=ni,
        diluted_eps=eps, cfo=cfo, capex=capex, operating_income=opinc, depr_amort=da,
        interest_expense=intexp, income_tax=tax, pretax_income=pretax,
        debt_lt_noncurrent=debt_nc, debt_lt_current=debt_c, debt_shortterm=debt_st,
        debt_combined=debt_cmb, cash=cash, equity=equity,
        gm_history=gm_hist, fcf_history=fcf_hist,
        revenue_annual_history=rev_annual_hist, revenue_prior_year=rev_prior_year,
        gm_fallback_used=fallback_used,
        interest_sign_normalized=interest_sign_normalized, interest_sign_note=interest_sign_note,
        debt_never_filed=debt_never_filed,
    )


def _history(companyfacts: dict, n: int = 5):
    """5-FY gross-margin and FCF history for the stability metrics (WP-3 item
    1 tail). GM uses GrossProfit when filed, else Revenue - CostOfRevenue with
    a per-year fallback flag (D3)."""
    rev_h = {a.fy_end: a for a in T.annual_history(companyfacts, tags.REVENUE, n, "USD")}
    gp_h = {a.fy_end: a for a in T.annual_history(companyfacts, tags.GROSS_PROFIT, n, "USD")}
    cor_h = {a.fy_end: a for a in T.annual_history(companyfacts, tags.COST_OF_REVENUE, n, "USD")}
    cfo_h = {a.fy_end: a for a in T.annual_history(companyfacts, tags.CFO, n, "USD")}
    capex_h = {a.fy_end: a for a in T.annual_history(companyfacts, tags.CAPEX, n, "USD")}

    gm_hist = []
    fallback_used = False
    for fye in sorted(rev_h, reverse=True)[:n]:
        rev = rev_h[fye].val
        if rev in (None, 0):
            continue
        if fye in gp_h:
            gm = gp_h[fye].val / rev
            gm_hist.append((fye, gm, False, rev, gp_h[fye].val))
        elif fye in cor_h:
            gp_val = rev - cor_h[fye].val
            fallback_used = True
            gm_hist.append((fye, gp_val / rev, True, rev, gp_val))
        # else: no GM derivable this year -> omitted from series, surfaced in DQ

    fcf_hist = []
    for fye in sorted(set(cfo_h) & set(capex_h), reverse=True)[:n]:
        fcf = cfo_h[fye].val - capex_h[fye].val
        fcf_hist.append((fye, fcf, cfo_h[fye].val, capex_h[fye].val))
    return gm_hist, fcf_hist, fallback_used


# ---------------------------------------------------------------------------
# Derived aggregates (with provenance) used by several metrics
# ---------------------------------------------------------------------------

def total_debt(b: FundamentalBundle) -> tuple[Optional[float], Provenance, list[str]]:
    """Total debt = LT-noncurrent + LT-current + short-term borrowings; or the
    combined `LongTermDebt` tag if the split is absent. Excludes lease
    liabilities (methodology A-DEBT) EXCEPT where a lease-inclusive fallback
    concept (fix 2, tags.DEBT_MAY_INCLUDE_LEASES) was the only one available —
    that documented deviation is flagged, not hidden. Returns
    (value, provenance, flags).

    Value is None only if NO debt tag is present at all AND the name has, at
    some point, actually filed a debt-instrument concept (surfaced in DQ as
    unknown). If the name has NEVER filed ANY debt instant tag across its
    whole companyfacts history, fix 4 (A-DEBT2) applies: total debt = 0.0 with
    flag `no_debt_tags_ever_filed`, so EV becomes computable for genuinely
    debt-free names (e.g. DEMO) instead of permanently null. A company that
    HAS filed a debt tag and simply carries zero currently still returns 0.0
    via the normal component-sum path above."""
    flags: list[str] = []
    components, provs, used = [], [], []
    for iv, label in [(b.debt_lt_noncurrent, "LT-noncurrent"),
                      (b.debt_lt_current, "LT-current"),
                      (b.debt_shortterm, "short-term")]:
        if iv.value is not None:
            components.append(iv.value)
            provs.append(_prov(iv))
            used.append(label)
            if iv.concept in tags.DEBT_MAY_INCLUDE_LEASES:
                flags.append(f"{label} via {iv.concept}: may include finance leases "
                            "(documented deviation from A-DEBT ex-lease definition, fix 2)")
        elif iv.stale:
            flags.append(f"{label}: {iv.note}")
    if components:
        prov = provs[0].merge(*provs[1:]) if len(provs) > 1 else provs[0]
        return sum(components), prov, [f"debt components: {', '.join(used)}"] + flags
    if b.debt_combined.value is not None:
        cflags = ["debt via combined LongTermDebt tag"]
        if b.debt_combined.concept in tags.DEBT_MAY_INCLUDE_LEASES:
            cflags.append(f"debt via {b.debt_combined.concept}: may include finance leases "
                          "(documented deviation from A-DEBT ex-lease definition, fix 2)")
        return b.debt_combined.value, _prov(b.debt_combined), cflags + flags
    if b.debt_combined.stale:
        flags.append(f"combined: {b.debt_combined.note}")
    if b.debt_never_filed:
        return 0.0, Provenance(), ["no_debt_tags_ever_filed", "A-DEBT2: no debt instant concept ever "
                                   "filed in companyfacts history; total debt treated as 0 "
                                   "(EV computable for debt-free name, fix 4 / DEMO case)"] + flags
    return None, Provenance(), ["no debt tag filed (treated as unknown, not zero)"] + flags


def net_debt(b: FundamentalBundle) -> tuple[Optional[float], Provenance, list[str]]:
    td, tprov, flags = total_debt(b)
    if b.cash.value is None:
        return None, tprov, flags + ["cash tag absent"]
    if td is None:
        return None, _prov(b.cash), flags
    prov = tprov.merge(_prov(b.cash))
    return td - b.cash.value, prov, flags


def ebit(b: FundamentalBundle) -> tuple[Optional[float], Provenance]:
    """EBIT proxy = operating income (OperatingIncomeLoss). Assumption A-EBIT:
    we use reported operating income rather than pretax+interest so EBIT is not
    contaminated by non-operating items; documented in methodology."""
    return b.operating_income.value, _prov(b.operating_income)


def ebitda(b: FundamentalBundle) -> tuple[Optional[float], Provenance, list[str]]:
    e, eprov = ebit(b)
    if e is None:
        return None, eprov, ["EBIT (operating income) absent"]
    if b.depr_amort.value is None:
        return None, eprov, ["D&A absent (EBITDA = EBIT + D&A undefined)"]
    return e + b.depr_amort.value, eprov.merge(_prov(b.depr_amort)), []


def fcf_ttm(b: FundamentalBundle) -> tuple[Optional[float], Provenance, list[str]]:
    if b.cfo.value is None:
        return None, Provenance(), ["CFO absent"]
    if b.capex.value is None:
        return None, _prov(b.cfo), ["capex absent"]
    return b.cfo.value - b.capex.value, _prov(b.cfo).merge(_prov(b.capex)), []


# ---------------------------------------------------------------------------
# Individual metrics
# ---------------------------------------------------------------------------

def _undefined(name: str, unit: str, reason: str, prov: Optional[Provenance] = None,
               inputs: Optional[dict] = None, flags: Optional[list] = None) -> Metric:
    return Metric(name=name, value=None, unit=unit, provenance=prov or Provenance(),
                  inputs=inputs or {}, flags=flags or [], note=reason)


def trailing_pe(b: FundamentalBundle, m: MarketInput) -> Metric:
    """Trailing P/E (EPS-based, cross-check column per the D5 amendment) =
    price / GAAP diluted TTM EPS. Undefined for EPS<=0 (D6) — recorded, never
    gated here. Share-count-biased when EPS is a quarter-sum under a moving
    share count (D5-b, SMPL case) — kept alongside `trailing_pe_mcap` (the
    gate-facing figure per the D5 amendment) as a cross-check, not replaced."""
    eps = b.diluted_eps
    prov = _prov(eps)
    if eps.value is None:
        return _undefined("trailing_pe", "x", "diluted TTM EPS unavailable", prov)
    if eps.value <= 0:
        return _undefined("trailing_pe", "x", f"EPS<=0 (={eps.value:.4f}); P/E undefined per D6",
                          prov, inputs={"diluted_eps_ttm": eps.value})
    if m.price is None:
        return _undefined("trailing_pe", "x", "price unavailable", prov,
                          inputs={"diluted_eps_ttm": eps.value})
    return Metric("trailing_pe", m.price / eps.value, "x", prov,
                  inputs={"price": m.price, "diluted_eps_ttm": eps.value,
                          "price_as_of": m.price_as_of, "price_source": m.price_source})


def trailing_pe_mcap(b: FundamentalBundle, m: MarketInput) -> Metric:
    """Post-reconciliation D5 AMENDMENT (2026-07-08, the maintainer, decision D5-b):
    gate-facing trailing P/E = market_cap / TTM GAAP net income.
    Share-count-consistent (unlike price/EPS-quarter-sum, which drifts under
    buybacks — SMPL case: EPS-based -1.19 vs identity -1.13 after ~9%
    buyback). Undefined when net income <= 0, same convention as D6 on the
    EPS-based figure. `trailing_pe` (EPS-based) is retained unchanged as the
    cross-check column; this function does not replace it."""
    ni = b.net_income
    prov = _prov(ni)
    if ni.value is None:
        return _undefined("trailing_pe_mcap", "x", "TTM net income unavailable", prov)
    if ni.value <= 0:
        return _undefined("trailing_pe_mcap", "x",
                          f"net income<=0 (={ni.value:,.0f}); P/E undefined per D6 convention",
                          prov, inputs={"net_income_ttm": ni.value})
    if m.market_cap is None:
        return _undefined("trailing_pe_mcap", "x", "market cap unavailable", prov,
                          inputs={"net_income_ttm": ni.value})
    return Metric("trailing_pe_mcap", m.market_cap / ni.value, "x", prov,
                  inputs={"market_cap": m.market_cap, "net_income_ttm": ni.value},
                  flags=["D5 amendment (2026-07-08): gate-facing P/E = market_cap / TTM net income "
                        "(share-count-consistent); trailing_pe (EPS-based) retained as cross-check"])


def enterprise_value(b: FundamentalBundle, m: MarketInput) -> Metric:
    """EV = market cap + net debt (total debt - cash & equivalents)."""
    if m.market_cap is None:
        return _undefined("enterprise_value", "USD", "market cap unavailable")
    nd, prov, flags = net_debt(b)
    if nd is None:
        return _undefined("enterprise_value", "USD",
                          "net debt undefined: " + "; ".join(flags), prov,
                          inputs={"market_cap": m.market_cap}, flags=flags)
    return Metric("enterprise_value", m.market_cap + nd, "USD", prov,
                  inputs={"market_cap": m.market_cap, "net_debt": nd}, flags=flags)


def ev_ebit(b: FundamentalBundle, m: MarketInput, ev: Metric) -> Metric:
    e, eprov = ebit(b)
    prov = ev.provenance.merge(eprov)
    if not ev.ok:
        return _undefined("ev_ebit", "x", "EV undefined", prov)
    if e is None:
        return _undefined("ev_ebit", "x", "EBIT (operating income) unavailable", prov,
                          inputs={"ev": ev.value})
    flags = ["EBIT<=0: ratio not meaningful"] if e <= 0 else []
    return Metric("ev_ebit", ev.value / e, "x", prov,
                  inputs={"ev": ev.value, "ebit_ttm": e}, flags=flags)


def ev_fcf(b: FundamentalBundle, m: MarketInput, ev: Metric) -> Metric:
    fcf, fprov, fflags = fcf_ttm(b)
    prov = ev.provenance.merge(fprov)
    if not ev.ok:
        return _undefined("ev_fcf", "x", "EV undefined", prov)
    if fcf is None:
        return _undefined("ev_fcf", "x", "FCF undefined: " + "; ".join(fflags), prov,
                          inputs={"ev": ev.value}, flags=fflags)
    flags = ["FCF<=0: ratio not meaningful"] if fcf <= 0 else []
    return Metric("ev_fcf", ev.value / fcf, "x", prov,
                  inputs={"ev": ev.value, "fcf_ttm": fcf}, flags=flags)


def fcf_yield(b: FundamentalBundle, m: MarketInput) -> Metric:
    fcf, fprov, fflags = fcf_ttm(b)
    if m.market_cap is None:
        return _undefined("fcf_yield", "ratio", "market cap unavailable", fprov)
    if fcf is None:
        return _undefined("fcf_yield", "ratio", "FCF undefined: " + "; ".join(fflags), fprov,
                          inputs={"market_cap": m.market_cap}, flags=fflags)
    return Metric("fcf_yield", fcf / m.market_cap, "ratio", fprov,
                  inputs={"fcf_ttm": fcf, "market_cap": m.market_cap})


def fcf_conversion(b: FundamentalBundle) -> Metric:
    """FCF conversion = FCF / net income."""
    fcf, fprov, fflags = fcf_ttm(b)
    ni = b.net_income
    prov = fprov.merge(_prov(ni))
    if fcf is None:
        return _undefined("fcf_conversion", "ratio", "FCF undefined: " + "; ".join(fflags), prov, flags=fflags)
    if ni.value is None:
        return _undefined("fcf_conversion", "ratio", "net income unavailable", prov,
                          inputs={"fcf_ttm": fcf})
    if ni.value <= 0:
        return _undefined("fcf_conversion", "ratio",
                          f"net income<=0 (={ni.value}); conversion not meaningful", prov,
                          inputs={"fcf_ttm": fcf, "net_income_ttm": ni.value})
    return Metric("fcf_conversion", fcf / ni.value, "ratio", prov,
                  inputs={"fcf_ttm": fcf, "net_income_ttm": ni.value})


def net_debt_ebitda(b: FundamentalBundle) -> Metric:
    nd, ndprov, ndflags = net_debt(b)
    eb, ebprov, ebflags = ebitda(b)
    prov = ndprov.merge(ebprov)
    if nd is None:
        return _undefined("net_debt_ebitda", "x", "net debt undefined: " + "; ".join(ndflags),
                          prov, flags=ndflags)
    if eb is None:
        return _undefined("net_debt_ebitda", "x", "EBITDA undefined: " + "; ".join(ebflags),
                          prov, inputs={"net_debt": nd}, flags=ebflags)
    if eb <= 0:
        return _undefined("net_debt_ebitda", "x", f"EBITDA<=0 (={eb}); ratio not meaningful",
                          prov, inputs={"net_debt": nd, "ebitda_ttm": eb})
    return Metric("net_debt_ebitda", nd / eb, "x", prov,
                  inputs={"net_debt": nd, "ebitda_ttm": eb}, flags=ndflags + ebflags)


def interest_coverage(b: FundamentalBundle) -> Metric:
    """Interest coverage = EBIT / interest expense. `b.interest_expense.value`
    already carries the fix-1 sign normalization (credit-balance net-interest
    concepts negated to expense convention in build_bundle), so this function
    consumes the corrected sign directly."""
    e, eprov = ebit(b)
    ie = b.interest_expense
    prov = eprov.merge(_prov(ie))
    if e is None:
        return _undefined("interest_coverage", "x", "EBIT unavailable", prov)
    if ie.value is None:
        return _undefined("interest_coverage", "x", "interest expense unavailable", prov,
                          inputs={"ebit_ttm": e})
    if ie.value == 0:
        return _undefined("interest_coverage", "x", "interest expense = 0 (no debt service)",
                          prov, inputs={"ebit_ttm": e, "interest_expense_ttm": 0.0})
    flags = []
    if b.interest_sign_normalized:
        flags.append(b.interest_sign_note)
    elif ie.value < 0:
        flags.append("interest tag reports net interest INCOME (<0); coverage uses |value|, "
                     "magnitude may understate gross interest expense")
    return Metric("interest_coverage", e / abs(ie.value), "x", prov,
                  inputs={"ebit_ttm": e, "interest_expense_ttm": ie.value}, flags=flags)


def roic(b: FundamentalBundle, tax_rate: float = ASSUMED_TAX_RATE) -> Metric:
    """ROIC = NOPAT / invested capital, NOPAT = EBIT x (1 - assumed tax rate),
    invested capital = total debt + total equity - cash (methodology A-ROIC).
    The tax rate is a STATED ASSUMPTION (flag on every row), not a per-name
    effective rate; effective rate is reported as an input for the hand-audit."""
    e, eprov = ebit(b)
    td, tdprov, tdflags = total_debt(b)
    flags = ["ROIC tax assumption = %.0f%% (A-ROIC, stated assumption)" % (tax_rate * 100)]
    if e is None:
        return _undefined("roic", "ratio", "EBIT unavailable", eprov, flags=flags)
    eq = b.equity
    if eq.value is None:
        return _undefined("roic", "ratio", "stockholders equity unavailable", eprov, flags=flags)
    if td is None:
        return _undefined("roic", "ratio", "total debt undefined (cannot form invested capital)",
                          eprov, flags=flags + tdflags)
    cash_v = b.cash.value or 0.0
    invested = td + eq.value - cash_v
    prov = eprov.merge(tdprov, _prov(eq), _prov(b.cash))
    if invested <= 0:
        return _undefined("roic", "ratio", f"invested capital<=0 (={invested}); ROIC undefined",
                          prov, inputs={"ebit_ttm": e, "invested_capital": invested}, flags=flags)
    nopat = e * (1 - tax_rate)
    # informational effective tax rate (not used in NOPAT)
    eff_tax = None
    if b.income_tax.value is not None and b.pretax_income.value not in (None, 0):
        eff_tax = b.income_tax.value / b.pretax_income.value
    return Metric("roic", nopat / invested, "ratio", prov,
                  inputs={"ebit_ttm": e, "assumed_tax_rate": tax_rate, "nopat": nopat,
                          "total_debt": td, "equity": eq.value, "cash": cash_v,
                          "invested_capital": invested, "effective_tax_rate_info": eff_tax},
                  flags=flags)


def gross_margin_ttm(b: FundamentalBundle) -> Metric:
    """Trailing gross margin. GrossProfit/Revenue when GP filed; else
    (Revenue - CostOfRevenue)/Revenue with the D3 fallback flag."""
    rev = b.revenue
    if rev.value in (None, 0):
        return _undefined("gross_margin_ttm", "ratio", "revenue unavailable or zero", _prov(rev))
    if b.gross_profit.value is not None:
        prov = _prov(b.gross_profit).merge(_prov(rev))
        return Metric("gross_margin_ttm", b.gross_profit.value / rev.value, "ratio", prov,
                      inputs={"gross_profit_ttm": b.gross_profit.value, "revenue_ttm": rev.value})
    if b.cost_of_revenue.value is not None:
        gp = rev.value - b.cost_of_revenue.value
        prov = _prov(rev).merge(_prov(b.cost_of_revenue))
        return Metric("gross_margin_ttm", gp / rev.value, "ratio", prov,
                      inputs={"revenue_ttm": rev.value, "cost_of_revenue_ttm": b.cost_of_revenue.value},
                      flags=["D3 fallback: GM = (Revenue - CostOfRevenue)/Revenue (GrossProfit unfiled)"])
    return _undefined("gross_margin_ttm", "ratio",
                      "neither GrossProfit nor CostOfRevenue filed (GM underivable, D3)", _prov(rev))


def revenue_growth_ttm_yoy(b: FundamentalBundle) -> Metric:
    """TTM revenue growth YoY = current TTM revenue / TTM revenue ending ~1
    year earlier, minus 1 (2026-07-20 addition, Phase-3 top-10 table). The
    prior-year leg is quarter-tiling only (no annual+ytd/annual-only
    fallback — see `stitch_ttm_prior_year_multi`), so this is undefined,
    never guessed, whenever four contiguous quarters can't be tiled a year
    back (e.g. a recent IPO or a fiscal-year change spanning the window)."""
    cur = b.revenue
    prior = b.revenue_prior_year
    if cur.value is None:
        return _undefined("revenue_growth_ttm_yoy", "ratio", "current TTM revenue unavailable", _prov(cur))
    if prior.value is None:
        return _undefined("revenue_growth_ttm_yoy", "ratio",
                          "prior-year TTM revenue undefined: " + (prior.note or "unknown"),
                          _prov(cur), inputs={"revenue_ttm": cur.value})
    if prior.value == 0:
        return _undefined("revenue_growth_ttm_yoy", "ratio",
                          "prior-year TTM revenue = 0 (growth undefined)",
                          _prov(cur).merge(_prov(prior)),
                          inputs={"revenue_ttm": cur.value, "revenue_ttm_prior_year": prior.value})
    prov = _prov(cur).merge(_prov(prior))
    return Metric("revenue_growth_ttm_yoy", cur.value / prior.value - 1, "ratio", prov,
                  inputs={"revenue_ttm": cur.value, "revenue_ttm_prior_year": prior.value,
                          "revenue_ttm_prior_year_period_end": prior.period_end})


def revenue_growth_fy_yoy(b: FundamentalBundle) -> Metric:
    """Latest full-fiscal-year revenue growth YoY = most recent FY revenue /
    prior FY revenue, minus 1 (2026-07-20 addition, Phase-3 top-10 table).
    Uses the same 5-FY annual revenue series as the GM-stability metric
    (`revenue_annual_history`, newest first); undefined with <2 FYs on file
    or a zero/missing prior-FY value."""
    hist = b.revenue_annual_history
    if len(hist) < 2:
        return _undefined("revenue_growth_fy_yoy", "ratio",
                          f"insufficient annual revenue history ({len(hist)} yr; need >=2)")
    latest, prior = hist[0], hist[1]
    if prior.val in (None, 0):
        return _undefined("revenue_growth_fy_yoy", "ratio",
                          "prior FY revenue = 0 or unavailable (growth undefined)",
                          inputs={"revenue_fy": latest.val, "revenue_fy_end": str(latest.fy_end)})
    return Metric("revenue_growth_fy_yoy", latest.val / prior.val - 1, "ratio",
                  Provenance(tags=["Revenues (annual)"], accns=[latest.accn, prior.accn],
                            period_end=latest.fy_end),
                  inputs={"revenue_fy": latest.val, "revenue_fy_end": str(latest.fy_end),
                          "revenue_prior_fy": prior.val, "revenue_prior_fy_end": str(prior.fy_end)})


def gm_stddev_5y(b: FundamentalBundle) -> Metric:
    """Population standard deviation of annual gross margin over up to 5 FYs
    (D8 stability component input). Needs >=2 years to be defined."""
    hist = b.gm_history
    if len(hist) < 2:
        return _undefined("gm_stddev_5y", "ratio",
                          f"insufficient GM history ({len(hist)} yr; need >=2)")
    gms = [g for (_, g, _, _, _) in hist]
    n = len(gms)
    mean = sum(gms) / n
    var = sum((x - mean) ** 2 for x in gms) / n  # population sigma
    sigma = math.sqrt(var)
    any_fallback = any(fb for (_, _, fb, _, _) in hist)
    ends = [fye for (fye, _, _, _, _) in hist]
    flags = ["includes D3-fallback GM year(s)"] if any_fallback else []
    return Metric("gm_stddev_5y", sigma, "ratio",
                  Provenance(tags=["GrossProfit/Revenue(+D3 fallback)"], period_end=max(ends)),
                  inputs={"gm_by_year": {str(fye): g for (fye, g, _, _, _) in hist},
                          "n_years": n, "mean_gm": mean}, flags=flags)


# ---------------------------------------------------------------------------
# Top-level: compute every metric for one name
# ---------------------------------------------------------------------------

CORE_INPUTS = ("revenue", "net_income", "cfo")


@dataclass
class MetricSet:
    ticker: str
    cik: str
    tier: str
    metrics: dict[str, Metric]
    bundle: FundamentalBundle
    core_ok: bool
    core_missing: list[str] = field(default_factory=list)
    note: Optional[str] = None


def compute_all(companyfacts: dict, m: MarketInput, as_of: Optional[date] = None,
                tax_rate: float = ASSUMED_TAX_RATE) -> MetricSet:
    """Compute every D-register metric for one name. If core inputs
    (revenue, net income, CFO) are unresolvable, return an empty metric set
    with a reason rather than a guess (WP-3 item 3)."""
    b = build_bundle(companyfacts, as_of=as_of)
    core_missing = [name for name, res in
                    (("revenue", b.revenue), ("net_income", b.net_income), ("cfo", b.cfo))
                    if not res.ok]
    if core_missing:
        return MetricSet(
            ticker=m.ticker, cik=m.cik, tier=m.tier, metrics={}, bundle=b,
            core_ok=False, core_missing=core_missing,
            note=f"core inputs unresolvable: {', '.join(core_missing)} -> metrics=null (no guess)",
        )

    ev = enterprise_value(b, m)
    metrics = {
        "trailing_pe": trailing_pe(b, m),
        "trailing_pe_mcap": trailing_pe_mcap(b, m),
        "enterprise_value": ev,
        "ev_ebit": ev_ebit(b, m, ev),
        "ev_fcf": ev_fcf(b, m, ev),
        "fcf_yield": fcf_yield(b, m),
        "fcf_conversion": fcf_conversion(b),
        "net_debt_ebitda": net_debt_ebitda(b),
        "interest_coverage": interest_coverage(b),
        "roic": roic(b, tax_rate=tax_rate),
        "gross_margin_ttm": gross_margin_ttm(b),
        "gm_stddev_5y": gm_stddev_5y(b),
        "revenue_growth_ttm_yoy": revenue_growth_ttm_yoy(b),
        "revenue_growth_fy_yoy": revenue_growth_fy_yoy(b),
    }
    return MetricSet(ticker=m.ticker, cik=m.cik, tier=m.tier, metrics=metrics,
                     bundle=b, core_ok=True)
