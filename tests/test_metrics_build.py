"""Build/rescue + DQ surfacing tests (WP-3 items 3, 6). SYNTHETIC fixtures."""

from __future__ import annotations

import pytest

from src.metrics.build import rescue_market_cap, build_row
from src.metrics.dq import build_dq
from src.metrics.library import compute_all, MarketInput
from tests import fixtures_ttm as F
from tests.test_metrics_library import _base_concepts, _market


# --- rescue-set market cap + D1 band ---------------------------------------

def _cf_with_shares(shares_list):
    cf = _base_concepts()
    cf["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": F.shares_concept(shares_list)}
    return cf


def test_rescue_admitted_within_band():
    cf = _cf_with_shares([F.instant_fact("2026-04-01", 20_000_000, "a", "2026-04-10")])
    mcap, sh, admitted, reason = rescue_market_cap(cf, price=15.0, floor=1e8, ceiling=5e8)
    assert mcap == pytest.approx(300_000_000)
    assert admitted is True
    assert "rescued" in reason


def test_rescue_not_admitted_outside_band_records_reason():
    cf = _cf_with_shares([F.instant_fact("2026-04-01", 20_000_000, "a", "2026-04-10")])
    mcap, sh, admitted, reason = rescue_market_cap(cf, price=100.0, floor=1e8, ceiling=5e8)
    assert admitted is False
    assert "outside D1 band" in reason
    # mcap still computed (recorded), not silently dropped
    assert mcap == pytest.approx(2_000_000_000)


def test_rescue_fails_when_dei_absent():
    cf = _base_concepts()  # no dei
    mcap, sh, admitted, reason = rescue_market_cap(cf, price=15.0, floor=1e8, ceiling=5e8)
    assert mcap is None and admitted is False
    assert "rescue failed" in reason


def test_rescue_fails_when_no_price():
    cf = _cf_with_shares([F.instant_fact("2026-04-01", 20_000_000, "a", "2026-04-10")])
    mcap, sh, admitted, reason = rescue_market_cap(cf, price=None, floor=1e8, ceiling=5e8)
    assert mcap is None and admitted is False
    assert "no price" in reason


def test_rescue_multi_class_summed():
    cf = _cf_with_shares([
        F.instant_fact("2026-04-01", 15_000_000, "a", "2026-04-10"),
        F.instant_fact("2026-04-01", 5_000_000, "a", "2026-04-10"),
    ])
    mcap, sh, admitted, reason = rescue_market_cap(cf, price=15.0, floor=1e8, ceiling=5e8)
    assert sh.is_multi_class is True
    assert mcap == pytest.approx(300_000_000)


# --- DQ surfacing -----------------------------------------------------------

def test_dq_flags_d3_fallback():
    ms = compute_all(_base_concepts(gp=None, cor=600), _market())
    dq = build_dq(ms)
    assert any("D3" in f for f in dq.fallbacks)


def test_dq_records_undefined_metric_reasons():
    ms = compute_all(_base_concepts(eps=-1.0), _market())
    dq = build_dq(ms)
    assert any("trailing_pe" in u for u in dq.undefined_metrics)


def test_dq_core_missing_report():
    usg = {"Revenues": F.four_discrete_quarters()}
    cf = F.companyfacts(concepts_usgaap=usg)
    ms = compute_all(cf, _market())
    dq = build_dq(ms)
    assert dq.core_ok is False
    assert dq.core_missing


def test_build_row_has_provenance_columns():
    ms = compute_all(_base_concepts(), _market())
    row = build_row("SYN", "1", "evaluated", ms)
    assert row["trailing_pe__tags"]
    assert row["trailing_pe__period_end"]
    assert row["roic__accns"] or row["roic"] == ""  # provenance present when value present


# --- post-reconciliation amendments (2026-07-08): flag reaches metrics.csv --

def test_never_filed_debt_flag_reaches_metrics_csv_row():
    # fix 4 / A-DEBT2 (DEMO case): no_debt_tags_ever_filed must appear in the
    # metrics.csv note column for enterprise_value (the DoD requirement that
    # the hand-audit can re-check the flag from the CSV alone).
    cf = _base_concepts()
    del cf["facts"]["us-gaap"]["LongTermDebtNoncurrent"]
    ms = compute_all(cf, _market(mcap=2000.0))
    row = build_row("DEMO", "33533", "evaluated", ms)
    assert "no_debt_tags_ever_filed" in row["enterprise_value__note"]
    assert row["enterprise_value"] != ""  # EV computable, not blank


def test_trailing_pe_mcap_column_present_in_metrics_csv_row():
    ms = compute_all(_base_concepts(ni=100), _market(mcap=2000.0))
    row = build_row("SYN", "1", "evaluated", ms)
    assert row["trailing_pe_mcap"] != ""
    assert float(row["trailing_pe_mcap"]) == pytest.approx(20.0)
    assert row["trailing_pe"] != ""  # cross-check column still present too
