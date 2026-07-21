"""Metric-library formula tests (WP-3 item 4). SYNTHETIC fixtures only."""

from __future__ import annotations

import math

import pytest

from src.metrics import library as L
from src.metrics.library import MarketInput, compute_all
from tests import fixtures_ttm as F


def _base_concepts(rev=1000, cor=600, gp=None, ni=100, eps=2.0, cfo=150, capex=50,
                   opinc=120, da=40, interest=10):
    """Build a full companyfacts with four discrete quarters per flow concept
    (each quarter = annual/4) so TTM equals the annual target."""
    def q(concept_unit, total, unit="USD"):
        per = total / 4.0
        block = {
            "units": {unit: [
                F.fact("2025-01-01", "2025-03-31", per, "a", "2026-02-01", "Q1"),
                F.fact("2025-04-01", "2025-06-30", per, "a", "2026-02-01", "Q2"),
                F.fact("2025-07-01", "2025-09-30", per, "a", "2026-02-01", "Q3"),
                F.fact("2025-10-01", "2025-12-31", per, "a", "2026-02-01", "Q4"),
            ]}
        }
        return block

    usg = {
        "Revenues": q("USD", rev),
        "NetIncomeLoss": q("USD", ni),
        "EarningsPerShareDiluted": q("USD/shares", eps, "USD/shares"),
        "NetCashProvidedByUsedInOperatingActivities": q("USD", cfo),
        "PaymentsToAcquirePropertyPlantAndEquipment": q("USD", capex),
        "OperatingIncomeLoss": q("USD", opinc),
        "DepreciationDepletionAndAmortization": q("USD", da),
        "InterestExpense": q("USD", interest),
        # balance-sheet instants (annual history for GM/FCF too)
        "LongTermDebtNoncurrent": {"units": {"USD": [F.instant_fact("2025-12-31", 300, "a", "2026-02-01")]}},
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [F.instant_fact("2025-12-31", 100, "a", "2026-02-01")]}},
        "StockholdersEquity": {"units": {"USD": [F.instant_fact("2025-12-31", 500, "a", "2026-02-01")]}},
    }
    if gp is not None:
        usg["GrossProfit"] = q("USD", gp)
    else:
        usg["CostOfRevenue"] = q("USD", cor)
    # add >=2 annual FYs so GM stddev / history is defined. When GrossProfit is
    # deliberately absent (gp is None) we add CostOfRevenue annuals instead, so
    # the D3 fallback path is exercised for both TTM and history.
    hist_items = [("Revenues", rev),
                  ("NetCashProvidedByUsedInOperatingActivities", cfo),
                  ("PaymentsToAcquirePropertyPlantAndEquipment", capex)]
    if gp is not None:
        hist_items.append(("GrossProfit", gp))
    else:
        hist_items.append(("CostOfRevenue", cor))
    for y, mult in ((2024, 0.9), (2025, 1.0)):
        for concept, total in hist_items:
            block = usg.setdefault(concept, {"units": {"USD": []}})
            block["units"]["USD"].append(
                F.fact(f"{y}-01-01", f"{y}-12-31", total * mult, "aa", f"{y+1}-02-01", "FY", "10-K"))
    return F.companyfacts(concepts_usgaap=usg)


def _market(mcap=2000.0, price=20.0):
    return MarketInput(ticker="SYN", cik="1", tier="evaluated", market_cap=mcap,
                       price=price, price_as_of="2026-02-01", price_source="test")


def test_trailing_pe_price_over_eps():
    ms = compute_all(_base_concepts(eps=2.0), _market(price=20.0))
    assert ms.metrics["trailing_pe"].value == pytest.approx(10.0)


def test_negative_eps_pe_undefined_per_d6():
    ms = compute_all(_base_concepts(eps=-1.2), _market())
    pe = ms.metrics["trailing_pe"]
    assert pe.value is None
    assert "D6" in pe.note


def test_enterprise_value_market_cap_plus_net_debt():
    ms = compute_all(_base_concepts(), _market(mcap=2000.0))
    ev = ms.metrics["enterprise_value"]
    # net debt = 300 - 100 = 200 -> EV = 2200
    assert ev.value == pytest.approx(2200.0)
    assert ev.inputs["net_debt"] == pytest.approx(200.0)


def test_ev_ebit_and_ev_fcf():
    ms = compute_all(_base_concepts(opinc=120, cfo=150, capex=50), _market(mcap=2000.0))
    # EV = 2200, EBIT = 120 -> EV/EBIT = 18.333
    assert ms.metrics["ev_ebit"].value == pytest.approx(2200 / 120)
    # FCF = 150-50 = 100 -> EV/FCF = 22
    assert ms.metrics["ev_fcf"].value == pytest.approx(22.0)


def test_fcf_yield_and_conversion():
    ms = compute_all(_base_concepts(cfo=150, capex=50, ni=100), _market(mcap=2000.0))
    assert ms.metrics["fcf_yield"].value == pytest.approx(100 / 2000)
    assert ms.metrics["fcf_conversion"].value == pytest.approx(100 / 100)


def test_net_debt_ebitda():
    ms = compute_all(_base_concepts(opinc=120, da=40), _market())
    # net debt 200, EBITDA = 120+40 = 160 -> 1.25
    assert ms.metrics["net_debt_ebitda"].value == pytest.approx(200 / 160)


def test_interest_coverage():
    ms = compute_all(_base_concepts(opinc=120, interest=10), _market())
    assert ms.metrics["interest_coverage"].value == pytest.approx(12.0)


def test_roic_uses_stated_tax_assumption():
    ms = compute_all(_base_concepts(opinc=120), _market())
    roic = ms.metrics["roic"]
    # NOPAT = 120*(1-0.21)=94.8; invested = 300+500-100 = 700 -> 0.1354
    assert roic.value == pytest.approx(94.8 / 700, rel=1e-6)
    assert any("assumption" in f for f in roic.flags)
    assert roic.inputs["assumed_tax_rate"] == 0.21


def test_gross_margin_direct():
    ms = compute_all(_base_concepts(rev=1000, gp=400), _market())
    gm = ms.metrics["gross_margin_ttm"]
    assert gm.value == pytest.approx(0.4)
    assert not any("D3 fallback" in f for f in gm.flags)


def test_gross_margin_d3_fallback_when_grossprofit_absent():
    ms = compute_all(_base_concepts(rev=1000, cor=600, gp=None), _market())
    gm = ms.metrics["gross_margin_ttm"]
    # GM = (1000-600)/1000 = 0.4 with D3 flag
    assert gm.value == pytest.approx(0.4)
    assert any("D3 fallback" in f for f in gm.flags)


def test_gm_stddev_needs_two_years():
    ms = compute_all(_base_concepts(), _market())
    sd = ms.metrics["gm_stddev_5y"]
    assert sd.value is not None
    assert sd.value >= 0


# --- revenue growth (2026-07-20, Phase-3 top-10 table) ---------------------

def test_revenue_growth_fy_yoy_from_annual_history():
    # _base_concepts() FY history: 2024 = rev*0.9, 2025 = rev*1.0 -> +11.11%
    ms = compute_all(_base_concepts(rev=1000), _market())
    g = ms.metrics["revenue_growth_fy_yoy"]
    assert g.value == pytest.approx((1000.0 / 900.0) - 1, rel=1e-6)
    assert g.inputs["revenue_fy"] == pytest.approx(1000.0)
    assert g.inputs["revenue_prior_fy"] == pytest.approx(900.0)


def test_revenue_growth_ttm_yoy_undefined_without_prior_year_quarters():
    # _base_concepts() only has discrete quarters for 2025 (annual-only facts
    # for 2024) -> nothing to tile a TTM ending ~2024-12-31 -> undefined, not
    # guessed.
    ms = compute_all(_base_concepts(), _market())
    g = ms.metrics["revenue_growth_ttm_yoy"]
    assert g.value is None
    assert "prior-year TTM revenue undefined" in g.note


def test_revenue_growth_ttm_yoy_defined_with_two_years_of_quarters():
    def q(total, year):
        per = total / 4.0
        return [
            F.fact(f"{year}-01-01", f"{year}-03-31", per, "a", "2026-02-01", "Q1"),
            F.fact(f"{year}-04-01", f"{year}-06-30", per, "a", "2026-02-01", "Q2"),
            F.fact(f"{year}-07-01", f"{year}-09-30", per, "a", "2026-02-01", "Q3"),
            F.fact(f"{year}-10-01", f"{year}-12-31", per, "a", "2026-02-01", "Q4"),
        ]
    usg = _base_concepts(rev=1100)["facts"]["us-gaap"]
    usg["Revenues"] = {"units": {"USD": q(1100, 2025) + q(1000, 2024)}}
    cf = F.companyfacts(concepts_usgaap=usg)
    ms = compute_all(cf, _market())
    g = ms.metrics["revenue_growth_ttm_yoy"]
    assert g.value == pytest.approx((1100.0 / 1000.0) - 1, rel=1e-6)
    assert g.inputs["revenue_ttm"] == pytest.approx(1100.0)
    assert g.inputs["revenue_ttm_prior_year"] == pytest.approx(1000.0)


def test_core_missing_returns_null_metrics_with_reason():
    # only revenue present, no net income / cfo
    usg = {"Revenues": F.four_discrete_quarters(vals=(100, 100, 100, 100))}
    cf = F.companyfacts(concepts_usgaap=usg)
    ms = compute_all(cf, _market())
    assert ms.core_ok is False
    assert ms.metrics == {}
    assert "net_income" in ms.core_missing and "cfo" in ms.core_missing


def test_provenance_present_on_every_metric():
    ms = compute_all(_base_concepts(), _market())
    for name, met in ms.metrics.items():
        if met.value is not None:
            assert met.provenance.period_end is not None, name
            assert met.provenance.tags, name


# =============================================================================
# Post-reconciliation amendments (2026-07-08) — WP-3b fixes.
# Source: output/reconciliation_5name_2026-07-08.md (5-name hand reconciliation
# against filed statements). Fixtures below are SYNTHETIC (see fixtures_ttm.py
# banner) but shaped after the real HAIN/DEMO cases cited in that record.
# =============================================================================

# --- fix 1: credit-balance interest-expense sign negation (HAIN case) ------

def test_credit_balance_interest_tag_negated_to_expense_convention():
    # InterestIncomeExpenseNet is credit-balance: a filed NET EXPENSE of 51,253
    # (HAIN FY25) arrives as -51,412 under XBRL sign convention in the
    # reconciliation record. Must be negated to positive expense convention.
    concepts = _base_concepts(interest=0)  # base has InterestExpense; override below
    del concepts["facts"]["us-gaap"]["InterestExpense"]
    net_interest_expense = -51_412.0  # filed as negative (credit-balance concept)
    concepts["facts"]["us-gaap"]["InterestIncomeExpenseNet"] = {
        "units": {"USD": [
            F.fact("2025-01-01", "2025-03-31", net_interest_expense / 4, "a", "2026-02-01", "Q1"),
            F.fact("2025-04-01", "2025-06-30", net_interest_expense / 4, "a", "2026-02-01", "Q2"),
            F.fact("2025-07-01", "2025-09-30", net_interest_expense / 4, "a", "2026-02-01", "Q3"),
            F.fact("2025-10-01", "2025-12-31", net_interest_expense / 4, "a", "2026-02-01", "Q4"),
        ]}
    }
    ms = compute_all(concepts, _market())
    b = ms.bundle
    assert b.interest_sign_normalized is True
    assert b.interest_expense.value == pytest.approx(51_412.0)  # negated to positive expense
    assert "sign normalized" in b.interest_sign_note
    ic = ms.metrics["interest_coverage"]
    assert ic.value == pytest.approx(120 / 51_412.0)  # opinc=120 default
    assert any("sign normalized" in fl for fl in ic.flags)


def test_pure_expense_tag_not_negated():
    # InterestExpense (debit-balance, pure expense tag) must be left unchanged.
    ms = compute_all(_base_concepts(interest=10), _market())
    b = ms.bundle
    assert b.interest_sign_normalized is False
    assert b.interest_expense.value == pytest.approx(10.0)
    ic = ms.metrics["interest_coverage"]
    assert not any("sign normalized" in fl for fl in ic.flags)


# --- fix 2: balance-sheet staleness guard + extended debt tags (HAIN case) --

def _hain_like_concepts(stale_debt_nc=821_181.0, fresh_nc=312.0, fresh_c=549_184.0,
                        include_current_fallback=True):
    """A name whose core TTM facts anchor at 2026-03-31 (four discrete 2025
    quarters, filed 2026-05-11, matching the base-fixture convention) but
    whose pure LongTermDebtNoncurrent tag is stale (2023, >550d before the
    anchor) while the lease-inclusive combined concepts are filed fresh at
    the anchor date — mirrors the HAIN reconciliation case (expected
    corrected total debt ~549,496 = 549,184 current + 312 LT)."""
    cf = _base_concepts(rev=4000, ni=100, cfo=150, capex=50, opinc=120, da=40)
    usg = cf["facts"]["us-gaap"]
    usg["LongTermDebtNoncurrent"] = {"units": {"USD": [
        F.instant_fact("2023-06-30", stale_debt_nc, "old", "2023-08-24"),
    ]}}
    usg["LongTermDebtAndCapitalLeaseObligations"] = {"units": {"USD": [
        F.instant_fact("2025-12-31", fresh_nc, "new", "2026-02-01"),
    ]}}
    if include_current_fallback:
        usg["LongTermDebtAndCapitalLeaseObligationsCurrent"] = {"units": {"USD": [
            F.instant_fact("2025-12-31", fresh_c, "new", "2026-02-01"),
        ]}}
    return cf


def test_stale_debt_instant_rejected_falls_back_to_lease_inclusive_tag_with_note():
    ms = compute_all(_hain_like_concepts(include_current_fallback=False), _market())
    b = ms.bundle
    assert b.debt_lt_noncurrent.stale is False  # the fallback concept resolved it
    assert b.debt_lt_noncurrent.value == pytest.approx(312.0)
    assert b.debt_lt_noncurrent.concept == "LongTermDebtAndCapitalLeaseObligations"
    assert b.debt_lt_current.value is None  # no fallback filed for current in this fixture
    td, prov, flags = L.total_debt(b)
    assert td == pytest.approx(312.0)  # only the fresh noncurrent lease-combo resolved
    assert any("may include finance leases" in f for f in flags)


def test_stale_debt_both_slots_combine_to_expected_hain_total():
    # both current and noncurrent slots resolve via the fresh lease-inclusive
    # fallback: 549,184 (current) + 312 (LT) = 549,496, per the reconciliation
    # record's expected corrected total debt for HAIN's Q3-FY26 10-Q.
    ms = compute_all(_hain_like_concepts(), _market())
    td, prov, flags = L.total_debt(ms.bundle)
    assert td == pytest.approx(549_184.0 + 312.0)
    assert any("LongTermDebtAndCapitalLeaseObligations" in f for f in flags)
    assert any("LongTermDebtAndCapitalLeaseObligationsCurrent" in f for f in flags)


def test_pure_debt_tag_preferred_when_it_is_itself_fresh():
    # sanity: the staleness guard should NOT override a pure debt tag that is
    # itself fresh -- lease-inclusive fallback only kicks in when the pure tag
    # is stale or absent.
    cf = _base_concepts(rev=4000, ni=100, cfo=150, capex=50, opinc=120, da=40)
    usg = cf["facts"]["us-gaap"]
    usg["LongTermDebtNoncurrent"] = {"units": {"USD": [
        F.instant_fact("2025-12-31", 700.0, "fresh", "2026-02-01"),
    ]}}
    usg["LongTermDebtAndCapitalLeaseObligations"] = {"units": {"USD": [
        F.instant_fact("2025-12-31", 999.0, "new", "2026-02-01"),
    ]}}
    ms = compute_all(cf, _market())
    assert ms.bundle.debt_lt_noncurrent.concept == "LongTermDebtNoncurrent"
    assert ms.bundle.debt_lt_noncurrent.value == pytest.approx(700.0)


def test_stale_inputs_surfaced_in_dq_report():
    from src.metrics.dq import build_dq
    ms = compute_all(_hain_like_concepts(include_current_fallback=False), _market())
    dqr = build_dq(ms)
    # LongTermDebtNoncurrent's stale 2023 candidate was rejected in favor of
    # the lease-inclusive fallback for the *noncurrent* slot, but the
    # *current* slot (LongTermDebtCurrent, never filed at all here) is simply
    # missing, not stale -- so assert on the debt_lt_noncurrent path directly
    # via a fixture where EVERY candidate for a slot is stale.
    cf = _hain_like_concepts(include_current_fallback=False)
    del cf["facts"]["us-gaap"]["LongTermDebtAndCapitalLeaseObligations"]
    ms2 = compute_all(cf, _market())
    assert ms2.bundle.debt_lt_noncurrent.stale is True
    dqr2 = build_dq(ms2)
    assert any("stale" in s.lower() for s in dqr2.stale_inputs)


# --- fix 3: Depreciation tag added to D&A priority list (DEMO case) ---------

def test_depreciation_tag_used_when_combined_da_concepts_absent():
    concepts = _base_concepts(da=451_523 * 4)  # will be overridden below
    usg = concepts["facts"]["us-gaap"]
    del usg["DepreciationDepletionAndAmortization"]
    usg["Depreciation"] = {"units": {"USD": [
        F.fact("2025-01-01", "2025-03-31", 451_523 / 4, "a", "2026-02-01", "Q1"),
        F.fact("2025-04-01", "2025-06-30", 451_523 / 4, "a", "2026-02-01", "Q2"),
        F.fact("2025-07-01", "2025-09-30", 451_523 / 4, "a", "2026-02-01", "Q3"),
        F.fact("2025-10-01", "2025-12-31", 451_523 / 4, "a", "2026-02-01", "Q4"),
    ]}}
    ms = compute_all(concepts, _market())
    assert ms.bundle.depr_amort.concept == "Depreciation"
    assert ms.bundle.depr_amort.value == pytest.approx(451_523.0)


def test_combined_da_concept_still_preferred_over_depreciation_when_both_present():
    ms = compute_all(_base_concepts(da=40), _market())
    assert ms.bundle.depr_amort.concept == "DepreciationDepletionAndAmortization"


# --- fix 4: A-DEBT2, never-filed debt => total debt = 0, EV computable ------
# (DEMO case: never files any debt instant tag; screen must not leave EV null
# for exactly the debt-free companies it's looking for.)

def test_never_filed_debt_treated_as_zero_with_flag():
    concepts = _base_concepts()
    usg = concepts["facts"]["us-gaap"]
    # remove the base fixture's debt tag entirely -- no debt concept anywhere.
    del usg["LongTermDebtNoncurrent"]
    ms = compute_all(concepts, _market(mcap=2000.0))
    b = ms.bundle
    assert b.debt_never_filed is True
    td, prov, flags = L.total_debt(b)
    assert td == 0.0
    assert "no_debt_tags_ever_filed" in flags
    ev = ms.metrics["enterprise_value"]
    assert ev.ok
    # net debt = 0 - cash(100) = -100 -> EV = mcap + net_debt = 2000 - 100
    assert ev.value == pytest.approx(1900.0)
    assert any("no_debt_tags_ever_filed" in f for f in ev.flags)


def test_never_filed_debt_flag_reaches_dq_report():
    from src.metrics.dq import build_dq
    concepts = _base_concepts()
    del concepts["facts"]["us-gaap"]["LongTermDebtNoncurrent"]
    ms = compute_all(concepts, _market())
    dqr = build_dq(ms)
    assert any("no_debt_tags_ever_filed" in n for n in dqr.notes)


def test_debt_tag_present_but_currently_absent_stays_unknown_not_zero():
    # sanity: a name that DID file debt tags historically (so debt_never_filed
    # is False) but has none resolving right now is still "unknown", not 0 --
    # A-DEBT2 only fires for names that have NEVER filed any debt concept.
    concepts = _base_concepts()
    usg = concepts["facts"]["us-gaap"]
    # keep a stale-but-present debt tag far outside the staleness window so it
    # gets rejected by fix 2, while any_instant_ever_filed still sees it.
    usg["LongTermDebtNoncurrent"] = {"units": {"USD": [
        F.instant_fact("2019-06-30", 999, "old", "2019-08-24"),
    ]}}
    ms = compute_all(concepts, _market())
    b = ms.bundle
    assert b.debt_never_filed is False
    td, prov, flags = L.total_debt(b)
    assert td is None
    assert any("unknown" in f for f in flags)


# --- D5 amendment: trailing_pe_mcap (market_cap / TTM net income) ----------

def test_trailing_pe_mcap_matches_mcap_over_net_income():
    ms = compute_all(_base_concepts(ni=100), _market(mcap=2000.0))
    pe_mcap = ms.metrics["trailing_pe_mcap"]
    assert pe_mcap.value == pytest.approx(2000.0 / 100.0)
    assert pe_mcap.inputs["net_income_ttm"] == pytest.approx(100.0)


def test_trailing_pe_mcap_undefined_when_ni_non_positive():
    ms = compute_all(_base_concepts(ni=-50), _market(mcap=2000.0))
    pe_mcap = ms.metrics["trailing_pe_mcap"]
    assert pe_mcap.value is None
    assert "D6" in pe_mcap.note


def test_trailing_pe_eps_based_retained_as_cross_check_alongside_mcap():
    # both metrics present, independently computed, and can diverge (D5-b,
    # SMPL-style share-count drift is not reproduced here, just presence of
    # both cross-check columns).
    ms = compute_all(_base_concepts(ni=100, eps=2.0), _market(mcap=2000.0, price=20.0))
    assert "trailing_pe" in ms.metrics
    assert "trailing_pe_mcap" in ms.metrics
    assert ms.metrics["trailing_pe"].value == pytest.approx(10.0)
    assert ms.metrics["trailing_pe_mcap"].value == pytest.approx(20.0)
