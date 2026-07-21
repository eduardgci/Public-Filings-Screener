"""Sensitivity sweep tests (WP-5 item 5, item 7). Verifies the sweep math
(survivor-count deltas, top-20 overlap) against a small synthetic population
where the expected outcome is known by construction."""

from __future__ import annotations

from src.config import load_thresholds
from src.metrics.library import MarketInput, compute_all
from src.screen.data import ScreenInput
from src.screen.sensitivity import run_sensitivity
from tests.test_metrics_library import _base_concepts


def _si(ticker, gm_pct, pe_mcap, mcap=200_000_000.0):
    rev = 1000.0
    cor = rev * (1 - gm_pct)
    ni = mcap / pe_mcap if pe_mcap else 1.0
    cf = _base_concepts(rev=rev, cor=cor, ni=ni, cfo=150, capex=10, opinc=120, da=40)
    m = MarketInput(ticker=ticker, cik="1", tier="evaluated", market_cap=mcap, price=20.0,
                    price_as_of="2026-02-01", price_source="test")
    ms = compute_all(cf, m)
    return ScreenInput(ticker=ticker, cik="1", tier="evaluated", core_ok=ms.core_ok,
                       core_missing=list(ms.core_missing), market_cap=mcap,
                       bundle=ms.bundle, metric_set=ms)


def _thresholds_with_grid():
    th = load_thresholds()
    return th


def test_lowering_gm_min_never_decreases_survivor_count():
    th = _thresholds_with_grid()
    # names straddling the GM grid (0.20 / 0.25 / 0.30)
    names = [_si(f"T{i}", gm, 10.0) for i, gm in enumerate([0.19, 0.22, 0.24, 0.26, 0.32])]
    result = run_sensitivity(names, th)
    points = {p.value: p.survivor_count for p in result["sweeps"]["gm_min"]}
    assert points[0.20] >= points[0.25] >= points[0.30]


def test_raising_pe_max_never_decreases_survivor_count():
    th = _thresholds_with_grid()
    names = [_si(f"T{i}", 0.30, pe) for i, pe in enumerate([18.0, 22.0, 26.0, 28.0])]
    result = run_sensitivity(names, th)
    points = {p.value: p.survivor_count for p in result["sweeps"]["pe_max"]}
    assert points[30.0] >= points[25.0] >= points[20.0]


def test_baseline_top20_overlap_with_itself_is_full():
    th = _thresholds_with_grid()
    names = [_si(f"T{i}", 0.30, 10.0) for i in range(5)]
    result = run_sensitivity(names, th)
    baseline_point = next(p for p in result["sweeps"]["gm_min"] if p.value == th["gross_margin"]["min"])
    assert baseline_point.survivor_count == result["baseline"]["survivor_count"]
    assert baseline_point.top20_overlap == len(result["baseline"]["top20"])


def test_render_sensitivity_markdown_smoke():
    from src.screen.sensitivity import render_sensitivity_markdown
    th = _thresholds_with_grid()
    names = [_si(f"T{i}", 0.30, 10.0) for i in range(3)]
    result = run_sensitivity(names, th)
    md = render_sensitivity_markdown(result)
    assert "Threshold sensitivity" in md
    assert "gm_min" in md
    assert "pe_max" in md
    assert "market_cap_floor_usd" in md
