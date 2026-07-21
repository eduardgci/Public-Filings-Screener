"""Gate tests (WP-5). SYNTHETIC fixtures — same provenance rules as
tests/fixtures/README.md and tests/fixtures_ttm.py: hand-built to exercise
gate mechanics, never cited as real filings data.

Division of labor: these tests verify the MECHANICS (gate math, NULL/stale
handling, null-config not-applied behavior) — never a "is this company
real" judgment.
"""

from __future__ import annotations

import copy

import pytest

from src.config import load_thresholds
from src.metrics.library import MarketInput, compute_all
from src.screen.data import ScreenInput
from src.screen.gates import evaluate_gates, GATE_ORDER
from tests import fixtures_ttm as F
from tests.test_metrics_library import _base_concepts, _market


def _thresholds():
    return load_thresholds()


def _si_from_concepts(cf, mcap=2000.0, price=20.0, ticker="SYN", tier="evaluated") -> ScreenInput:
    m = MarketInput(ticker=ticker, cik="1", tier=tier, market_cap=mcap, price=price,
                    price_as_of="2026-02-01", price_source="test")
    ms = compute_all(cf, m)
    return ScreenInput(ticker=ticker, cik="1", tier=tier, core_ok=ms.core_ok,
                       core_missing=list(ms.core_missing), market_cap=mcap,
                       bundle=ms.bundle, metric_set=ms)


def _add_annual_history(cf, concept, vals_by_year: dict[int, float], accn="hist", filed="2026-02-01"):
    """vals_by_year: {fiscal_year_offset_from_2025: value}, e.g. {0: FY2025,
    -1: FY2024, -2: FY2023}. Adds annual (~365d) duration facts for `concept`."""
    facts = []
    for offset, val in vals_by_year.items():
        yr = 2025 + offset
        facts.append(F.fact(f"{yr}-01-01", f"{yr}-12-31", val, accn, filed, "FY", "10-K"))
    cf.setdefault("facts", {}).setdefault("us-gaap", {})[concept] = F.usd_concept(facts)
    return cf


# --- gross margin gate ------------------------------------------------------

def test_gm_gate_passes_at_or_above_min():
    th = _thresholds()
    si = _si_from_concepts(_base_concepts(rev=1000, gp=None, cor=600))  # GM = 40%
    oc = evaluate_gates(si, th)
    assert oc.gates["gross_margin"].passed is True


def test_gm_gate_fails_below_min():
    th = _thresholds()
    si = _si_from_concepts(_base_concepts(rev=1000, cor=900))  # GM = 10% < 25%
    oc = evaluate_gates(si, th)
    assert oc.gates["gross_margin"].passed is False
    assert "gross_margin_ttm" in oc.gates["gross_margin"].reason


def test_gm_gate_null_input_fails_not_silently_passes():
    th = _thresholds()
    cf = _base_concepts()
    # remove both GrossProfit and CostOfRevenue candidates -> GM undefined
    del cf["facts"]["us-gaap"]["CostOfRevenue"]
    si = _si_from_concepts(cf)
    oc = evaluate_gates(si, th)
    assert oc.gates["gross_margin"].passed is False
    assert "input unavailable" in oc.gates["gross_margin"].reason


# --- valuation P/E gate (D5-AMENDED: trailing_pe_mcap, not trailing_pe) ----

def test_pe_gate_uses_trailing_pe_mcap_not_eps_pe():
    th = _thresholds()
    # EPS-based P/E would be undefined (EPS<=0) but trailing_pe_mcap should
    # still gate on NI/mcap if NI>0 -- construct NI>0 with EPS<=0 to prove the
    # gate reads the mcap-based metric, not the EPS one.
    cf = _base_concepts(ni=100, eps=-1.0)
    si = _si_from_concepts(cf, mcap=1000.0)  # PE_mcap = 1000/100 = 10 < 25
    oc = evaluate_gates(si, th)
    assert oc.gates["valuation_pe"].passed is True
    assert si.metric_set.metrics["trailing_pe"].value is None  # EPS-based undefined, as expected
    assert si.metric_set.metrics["trailing_pe_mcap"].value == pytest.approx(10.0)


def test_pe_gate_fails_above_max():
    th = _thresholds()
    cf = _base_concepts(ni=10)
    si = _si_from_concepts(cf, mcap=1000.0)  # PE_mcap = 100 > 25
    oc = evaluate_gates(si, th)
    assert oc.gates["valuation_pe"].passed is False


def test_pe_gate_null_market_cap_fails_not_silently_passes():
    th = _thresholds()
    si = _si_from_concepts(_base_concepts(ni=100), mcap=None)
    oc = evaluate_gates(si, th)
    assert oc.gates["valuation_pe"].passed is False
    assert "input unavailable" in oc.gates["valuation_pe"].reason


def test_pe_gate_stale_net_income_flow_fails_gate():
    """Reproduces the handoff's explicit gap: a TTM flow (here net_income,
    trailing_pe_mcap's numerator input) whose period_end lags the anchor
    period by >120d must be treated unavailable for gating, even though the
    scalar metric value is computed and would otherwise pass."""
    th = _thresholds()
    cf = _base_concepts(ni=100)
    # revenue/cfo stay "fresh" (2025 quarters, anchor ~2025-12-31); net_income
    # is overridden with a stale annual fact from years earlier.
    cf["facts"]["us-gaap"]["NetIncomeLoss"] = F.usd_concept([
        F.fact("2020-01-01", "2020-03-31", 25, "old", "2020-05-01", "Q1"),
        F.fact("2020-04-01", "2020-06-30", 25, "old", "2020-08-01", "Q2"),
        F.fact("2020-07-01", "2020-09-30", 25, "old", "2020-11-01", "Q3"),
        F.fact("2020-10-01", "2020-12-31", 25, "old", "2021-02-01", "Q4"),
    ])
    si = _si_from_concepts(cf, mcap=1000.0)
    # core inputs still resolve (net_income has a value, just stale)
    assert si.core_ok is True
    oc = evaluate_gates(si, th)
    assert oc.gates["valuation_pe"].passed is False
    assert "stale" in oc.gates["valuation_pe"].reason.lower()


# --- FCF gate ----------------------------------------------------------------

def test_fcf_gate_passes_ttm_positive_cfo_positive_majority_positive():
    th = _thresholds()
    cf = _base_concepts(cfo=150, capex=50)  # TTM FCF = 100 > 0, CFO=150>0
    _add_annual_history(cf, "NetCashProvidedByUsedInOperatingActivities", {0: 150, -1: 140, -2: 130})
    _add_annual_history(cf, "PaymentsToAcquirePropertyPlantAndEquipment", {0: 50, -1: 50, -2: 200})
    # FY2025: FCF=100>0, FY2024: FCF=90>0, FY2023: FCF=-70<0 -> majority (2/3) positive
    si = _si_from_concepts(cf)
    oc = evaluate_gates(si, th)
    assert oc.gates["fcf"].passed is True


def test_fcf_gate_fails_ttm_negative():
    th = _thresholds()
    cf = _base_concepts(cfo=10, capex=50)  # TTM FCF = -40
    _add_annual_history(cf, "NetCashProvidedByUsedInOperatingActivities", {0: 10, -1: 140, -2: 130})
    _add_annual_history(cf, "PaymentsToAcquirePropertyPlantAndEquipment", {0: 50, -1: 50, -2: 50})
    si = _si_from_concepts(cf)
    oc = evaluate_gates(si, th)
    assert oc.gates["fcf"].passed is False
    assert "TTM FCF" in oc.gates["fcf"].reason


def test_fcf_gate_fails_when_majority_not_positive():
    th = _thresholds()
    cf = _base_concepts(cfo=150, capex=50)  # TTM FCF positive
    _add_annual_history(cf, "NetCashProvidedByUsedInOperatingActivities", {0: 150, -1: 10, -2: 10})
    _add_annual_history(cf, "PaymentsToAcquirePropertyPlantAndEquipment", {0: 50, -1: 50, -2: 50})
    # FY2025: 100>0, FY2024: -40<0, FY2023: -40<0 -> only 1/3 positive
    si = _si_from_concepts(cf)
    oc = evaluate_gates(si, th)
    assert oc.gates["fcf"].passed is False
    assert "1/3" in oc.gates["fcf"].reason


def test_fcf_gate_fails_when_history_incomplete_not_silent_pass():
    th = _thresholds()
    cf = _base_concepts(cfo=150, capex=50)  # TTM positive, but only 1 year of history
    _add_annual_history(cf, "NetCashProvidedByUsedInOperatingActivities", {0: 150})
    _add_annual_history(cf, "PaymentsToAcquirePropertyPlantAndEquipment", {0: 50})
    si = _si_from_concepts(cf)
    oc = evaluate_gates(si, th)
    assert oc.gates["fcf"].passed is False
    assert "input unavailable" in oc.gates["fcf"].reason


def test_fcf_gate_null_cfo_fails_not_silently_passes():
    th = _thresholds()
    cf = _base_concepts()
    del cf["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"]
    si = _si_from_concepts(cf)
    # CFO is a core input -> core_ok False -> whole gate set fails with core-missing reason
    assert si.core_ok is False
    oc = evaluate_gates(si, th)
    assert oc.gates["fcf"].passed is False


# --- leverage / interest_coverage: NULL in v1 config = not applied ---------

def test_leverage_gate_not_applied_when_config_null():
    th = _thresholds()
    assert th["fcf_gate"]["leverage_ceiling_net_debt_ebitda"] is None
    si = _si_from_concepts(_base_concepts())
    oc = evaluate_gates(si, th)
    assert oc.gates["leverage"].passed is None
    assert "not gated" in oc.gates["leverage"].reason


def test_interest_coverage_gate_not_applied_when_config_null():
    th = _thresholds()
    assert th["fcf_gate"]["interest_coverage_min"] is None
    si = _si_from_concepts(_base_concepts())
    oc = evaluate_gates(si, th)
    assert oc.gates["interest_coverage"].passed is None


def test_leverage_gate_applies_when_config_set():
    """Prove the plumbing works the moment a future config turns the gate on
    -- not exercised in the frozen v1 run, but must not require a rewrite."""
    th = _thresholds()
    th = copy.deepcopy(th)
    th["fcf_gate"]["leverage_ceiling_net_debt_ebitda"] = 2.0
    cf = _base_concepts(da=40, opinc=120)  # EBITDA computable
    si = _si_from_concepts(cf)
    oc = evaluate_gates(si, th)
    assert oc.gates["leverage"].passed is not None


def test_null_gates_never_fail_core_missing_rows_either():
    """A core-missing row still gets `not_applied` (never `fail`) for a
    globally-null gate -- the gate isn't being applied to ANYONE this run."""
    th = _thresholds()
    cf = _base_concepts()
    del cf["facts"]["us-gaap"]["Revenues"]
    if "RevenueFromContractWithCustomerExcludingAssessedTax" in cf["facts"]["us-gaap"]:
        del cf["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]
    si = _si_from_concepts(cf)
    assert si.core_ok is False
    oc = evaluate_gates(si, th)
    assert oc.core_ok is False
    assert oc.gates["leverage"].passed is None
    assert oc.gates["interest_coverage"].passed is None
    # but an APPLIED gate still fails (never a silent pass) with the core-missing reason
    assert oc.gates["gross_margin"].passed is False
    assert "core inputs unresolvable" in oc.gates["gross_margin"].reason


# --- overall survival + core-missing outcome --------------------------------

def test_survives_all_applied_gates_true_when_all_pass():
    th = _thresholds()
    cf = _base_concepts(rev=1000, cor=600, ni=100, cfo=150, capex=50)
    _add_annual_history(cf, "NetCashProvidedByUsedInOperatingActivities", {0: 150, -1: 140, -2: 130})
    _add_annual_history(cf, "PaymentsToAcquirePropertyPlantAndEquipment", {0: 50, -1: 50, -2: 50})
    si = _si_from_concepts(cf, mcap=1000.0)  # PE_mcap = 10 < 25
    oc = evaluate_gates(si, th)
    assert oc.survives_all_applied_gates is True
    assert oc.failing_gates == []


def test_survives_all_applied_gates_false_when_one_fails():
    th = _thresholds()
    cf = _base_concepts(rev=1000, cor=900, ni=100, cfo=150, capex=50)  # GM fails
    si = _si_from_concepts(cf, mcap=1000.0)
    oc = evaluate_gates(si, th)
    assert oc.survives_all_applied_gates is False
    assert "gross_margin" in oc.failing_gates


def test_core_missing_row_fails_every_applied_gate_with_reason():
    th = _thresholds()
    cf = _base_concepts()
    del cf["facts"]["us-gaap"]["NetIncomeLoss"]
    si = _si_from_concepts(cf)
    assert si.core_ok is False
    oc = evaluate_gates(si, th)
    for name in ("gross_margin", "valuation_pe", "fcf"):
        assert oc.gates[name].passed is False
        assert oc.gates[name].reason  # never empty -- always a stated reason
    assert oc.survives_all_applied_gates is False
