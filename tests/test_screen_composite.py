"""Composite score tests (WP-5 item 4, item 7). Determinism, tie-breaking,
missing-component handling, rank-normalization direction (higher raw =
better rank for fcf_yield/roic; inverted for GM sigma and net leverage)."""

from __future__ import annotations

from src.metrics.library import MarketInput, compute_all
from src.screen.composite import compute_composite
from src.screen.data import ScreenInput
from tests import fixtures_ttm as F
from tests.test_metrics_library import _base_concepts


def _si(ticker, rev=1000, cor=600, ni=100, cfo=150, capex=50, opinc=120, da=40,
       mcap=1000.0, extra_years=None):
    cf = _base_concepts(rev=rev, cor=cor, ni=ni, cfo=cfo, capex=capex, opinc=opinc, da=da)
    if extra_years:
        # add extra FY GM history so gm_stddev_5y is computable and varies
        facts_rev, facts_cor = [], []
        for offset, (r, c) in extra_years.items():
            yr = 2025 + offset
            facts_rev.append(F.fact(f"{yr}-01-01", f"{yr}-12-31", r, "h", "2026-02-01", "FY", "10-K"))
            facts_cor.append(F.fact(f"{yr}-01-01", f"{yr}-12-31", c, "h", "2026-02-01", "FY", "10-K"))
        cf["facts"]["us-gaap"]["Revenues"] = F.usd_concept(
            cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"] + facts_rev)
        cf["facts"]["us-gaap"]["CostOfRevenue"] = F.usd_concept(
            cf["facts"]["us-gaap"].get("CostOfRevenue", {"units": {"USD": []}})["units"]["USD"] + facts_cor)
    m = MarketInput(ticker=ticker, cik="1", tier="evaluated", market_cap=mcap, price=20.0,
                    price_as_of="2026-02-01", price_source="test")
    ms = compute_all(cf, m)
    return ScreenInput(ticker=ticker, cik="1", tier="evaluated", core_ok=ms.core_ok,
                       core_missing=list(ms.core_missing), market_cap=mcap,
                       bundle=ms.bundle, metric_set=ms)


def test_composite_ranks_higher_fcf_yield_and_roic_better():
    # A: higher FCF yield & ROIC than B (all else similar) -> A should score higher
    a = _si("A", cfo=200, capex=20, ni=150, opinc=150, mcap=1000.0)
    b = _si("B", cfo=110, capex=100, ni=20, opinc=30, mcap=1000.0)
    ranked = compute_composite([a, b])
    by_ticker = {r.ticker: r for r in ranked}
    assert by_ticker["A"].score > by_ticker["B"].score
    assert by_ticker["A"].rank == 1
    assert by_ticker["B"].rank == 2


def test_composite_deterministic_tiebreak_by_ticker():
    # Two names with identical inputs -> identical score -> alphabetical tiebreak
    a = _si("ZZZ", mcap=1000.0)
    b = _si("AAA", mcap=1000.0)
    ranked = compute_composite([a, b])
    assert [r.ticker for r in ranked] == ["AAA", "ZZZ"]
    assert ranked[0].rank == 1 and ranked[1].rank == 2


def test_composite_missing_component_does_not_crash_ranks_from_available():
    # C has no debt/ebitda data resolvable for net_debt_ebitda -> that
    # component is unavailable for C but the other 3 still rank it.
    a = _si("A", mcap=1000.0)
    c = _si("C", mcap=1000.0)
    # zero out c's EBITDA input to make net_debt_ebitda undefined
    c.bundle.depr_amort.value = None
    c.metric_set.metrics["net_debt_ebitda"].value = None
    ranked = compute_composite([a, c])
    by_ticker = {r.ticker: r for r in ranked}
    assert by_ticker["C"].components["net_leverage_inverted"].available is False
    assert by_ticker["C"].n_components_available == 3
    assert by_ticker["C"].score is not None  # still ranked from 3 available components


def test_composite_computes_from_survivor_set_only():
    a = _si("A", mcap=1000.0)
    b = _si("B", mcap=1000.0)
    ranked_pair = compute_composite([a, b])
    ranked_solo = compute_composite([a])
    # percentile rank is population-relative, so scores can differ between runs
    assert ranked_solo[0].score is not None
    assert len(ranked_pair) == 2
    assert len(ranked_solo) == 1


def test_empty_survivor_list_returns_empty():
    assert compute_composite([]) == []
