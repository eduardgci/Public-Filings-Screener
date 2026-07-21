"""End-to-end smoke test for src/screen/run.py's row-building + CSV/summary
plumbing, against a tiny synthetic metrics.csv-shaped input (not the frozen
1,112-row file -- that's exercised by the maintainer's real
`python3 -m src.screen.run` DoD run, not by the offline test suite)."""

from __future__ import annotations

from src.config import load_thresholds
from src.metrics.library import MarketInput, compute_all
from src.screen.data import ScreenInput
from src.screen.run import build_results_rows, csv_fieldnames
from tests import fixtures_ttm as F
from tests.test_metrics_library import _base_concepts


def _add_3y_positive_fcf_history(cf, cfo=150, capex=10):
    """Gives the FCF gate's majority-positive-of-3-years input a clean pass
    (3/3 positive) so tests can isolate the gate they're actually exercising."""
    cfo_facts = [F.fact(f"{yr}-01-01", f"{yr}-12-31", cfo, "h", "2026-02-01", "FY", "10-K")
                for yr in (2023, 2024, 2025)]
    capex_facts = [F.fact(f"{yr}-01-01", f"{yr}-12-31", capex, "h", "2026-02-01", "FY", "10-K")
                  for yr in (2023, 2024, 2025)]
    cf["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"] = F.usd_concept(cfo_facts)
    cf["facts"]["us-gaap"]["PaymentsToAcquirePropertyPlantAndEquipment"] = F.usd_concept(capex_facts)
    return cf


def _si(ticker, **kw):
    cf = _base_concepts(**kw)
    _add_3y_positive_fcf_history(cf, cfo=kw.get("cfo", 150), capex=kw.get("capex", 50))
    m = MarketInput(ticker=ticker, cik="1", tier="evaluated", market_cap=1000.0, price=20.0,
                    price_as_of="2026-02-01", price_source="test")
    ms = compute_all(cf, m)
    return ScreenInput(ticker=ticker, cik="1", tier="evaluated", core_ok=ms.core_ok,
                       core_missing=list(ms.core_missing), market_cap=1000.0,
                       bundle=ms.bundle, metric_set=ms)


def test_build_results_rows_every_row_has_every_field():
    th = load_thresholds()
    survivor = _si("SURV", rev=1000, cor=600, ni=100, cfo=150, capex=10)
    failer = _si("FAIL", rev=1000, cor=900, ni=100, cfo=150, capex=10)  # GM fails
    rows, outcomes, ranked = build_results_rows([survivor, failer], th)
    fields = set(csv_fieldnames())
    for row in rows:
        assert fields.issubset(set(row.keys()) | fields)  # every declared field is populated (possibly "")
        for f in fields:
            assert f in row


def test_build_results_rows_survivor_gets_composite_rank_failer_does_not():
    th = load_thresholds()
    survivor = _si("SURV", rev=1000, cor=600, ni=100, cfo=150, capex=10)
    failer = _si("FAIL", rev=1000, cor=900, ni=100, cfo=150, capex=10)
    rows, outcomes, ranked = build_results_rows([survivor, failer], th)
    by_ticker = {r["ticker"]: r for r in rows}
    assert by_ticker["SURV"]["survives_all_applied_gates"] is True
    assert by_ticker["SURV"]["composite_rank"] != ""
    assert by_ticker["FAIL"]["survives_all_applied_gates"] is False
    assert by_ticker["FAIL"]["composite_rank"] == ""
    assert "gross_margin" in by_ticker["FAIL"]["failing_gates"]


def test_build_results_rows_never_drops_a_name():
    th = load_thresholds()
    names = [_si(f"T{i}", rev=1000, cor=600 + i * 50, ni=100, cfo=150, capex=10) for i in range(6)]
    rows, outcomes, ranked = build_results_rows(names, th)
    assert len(rows) == len(names)
    assert {r["ticker"] for r in rows} == {si.ticker for si in names}
