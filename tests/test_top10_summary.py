"""Tests for src/report/top10_summary.py (Phase-3 top-10 numbers table,
methodology.md §3, revised 2026-07-20). SYNTHETIC fixtures -- mechanics only,
never real filing data (same convention as tests/fixtures_ttm.py)."""

from __future__ import annotations

import csv

import openpyxl
import pytest

from src.report.top10_summary import METRIC_COLUMNS, build_rows, write_xlsx


def _write_csv(path, fieldnames, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(r)


@pytest.fixture
def sample_paths(tmp_path):
    screen_results = tmp_path / "screen_results.csv"
    metrics = tmp_path / "metrics.csv"
    universe = tmp_path / "universe.csv"

    # 12 survivors ranked 1-12; only top 10 should make the cut. One non-survivor
    # (no composite_rank at all) must never appear.
    screen_rows = [
        {"ticker": f"T{i:02d}", "composite_rank": str(i), "composite_score": str(1.0 - i * 0.05)}
        for i in range(1, 13)
    ]
    screen_rows.append({"ticker": "NOSCORE", "composite_rank": "", "composite_score": ""})
    _write_csv(screen_results, ["ticker", "composite_rank", "composite_score"], screen_rows)

    metrics_rows = []
    for i in range(1, 13):
        ticker = f"T{i:02d}"
        row = {
            "ticker": ticker,
            "revenue_growth_ttm_yoy": repr(0.10 + i * 0.001),
            "revenue_growth_ttm_yoy__note": "",
            "revenue_growth_fy_yoy": repr(0.08),
            "revenue_growth_fy_yoy__note": "",
            "gross_margin_ttm": repr(0.35),
            "gross_margin_ttm__note": "",
            "trailing_pe_mcap": repr(12.5),
            "trailing_pe_mcap__note": "",
            "ev_ebit": repr(8.2),
            "ev_ebit__note": "",
            "ev_fcf": repr(9.1),
            "ev_fcf__note": "",
            "fcf_yield": repr(0.09),
            "fcf_yield__note": "",
            "roic": repr(0.14),
            "roic__note": "",
            "net_debt_ebitda": "" if ticker != "T03" else "",
            "net_debt_ebitda__note": "" if ticker != "T03" else "net debt undefined: cash tag absent",
        }
        metrics_rows.append(row)
    fieldnames = list(metrics_rows[0].keys())
    _write_csv(metrics, fieldnames, metrics_rows)

    universe_rows = [{"ticker": f"T{i:02d}", "name": f"Test Co {i}"} for i in range(1, 13)]
    _write_csv(universe, ["ticker", "name"], universe_rows)

    return screen_results, metrics, universe


def test_top10_filters_and_sorts_by_composite_rank(sample_paths):
    screen_results, metrics, universe = sample_paths
    rows = build_rows(screen_results, metrics, universe, top_n=10)
    assert len(rows) == 10
    assert [r["rank"] for r in rows] == list(range(1, 11))
    assert [r["ticker"] for r in rows] == [f"T{i:02d}" for i in range(1, 11)]
    assert all(r["ticker"] != "NOSCORE" for r in rows)
    assert all(r["rank"] <= 11 for r in rows)  # rank 11, 12 excluded by top_n
    assert 11 not in [r["rank"] for r in rows]


def test_metric_values_joined_from_metrics_csv(sample_paths):
    screen_results, metrics, universe = sample_paths
    rows = build_rows(screen_results, metrics, universe, top_n=10)
    r1 = rows[0]
    assert r1["company"] == "Test Co 1"
    assert r1["gross_margin_ttm"] == pytest.approx(0.35)
    assert r1["roic"] == pytest.approx(0.14)


def test_undefined_metric_surfaces_note_not_silently_blank(sample_paths):
    screen_results, metrics, universe = sample_paths
    rows = build_rows(screen_results, metrics, universe, top_n=10)
    t03 = next(r for r in rows if r["ticker"] == "T03")
    assert t03["net_debt_ebitda"] is None
    assert "Net Debt/EBITDA" in t03["undefined_notes"]
    assert "cash tag absent" in t03["undefined_notes"]


def test_write_xlsx_roundtrip(sample_paths, tmp_path):
    screen_results, metrics, universe = sample_paths
    rows = build_rows(screen_results, metrics, universe, top_n=10)
    out_path = tmp_path / "top10.xlsx"
    write_xlsx(rows, out_path, source_note="test provenance line")

    wb = openpyxl.load_workbook(out_path)
    ws = wb["Top 10"]
    header = [c.value for c in ws[1]]
    assert header[0:3] == ["Rank", "Ticker", "Company"]
    assert "Notes (undefined figures only)" in header
    # 10 data rows + header
    data_rows = [row for row in ws.iter_rows(min_row=2, max_row=11, values_only=True)]
    assert len(data_rows) == 10
    assert data_rows[0][1] == "T01"  # ticker column


# --- integrity flags reach the deliverable ---------------------------------

def test_integrity_flags_are_carried_into_top_n_rows(tmp_path):
    """A name can rank #1 and still be a mechanical artifact. The flag has to
    survive the join into the xlsx, or the reader never sees it."""
    screen = tmp_path / "screen_results.csv"
    screen.write_text(
        "ticker,composite_rank,composite_score,integrity_flags,integrity_notes\n"
        "AAA,1,0.9,implausible_pe|pending_ma,pe=0.4\n"
        "BBB,2,0.8,,\n",
        encoding="utf-8",
    )
    metrics = tmp_path / "metrics.csv"
    metrics.write_text("ticker\nAAA\nBBB\n", encoding="utf-8")
    universe = tmp_path / "universe.csv"
    universe.write_text("ticker,name\nAAA,Alpha Co\nBBB,Beta Co\n", encoding="utf-8")

    rows = build_rows(screen, metrics, universe, top_n=10)
    by_ticker = {r["ticker"]: r for r in rows}
    assert by_ticker["AAA"]["integrity_flags"] == "implausible_pe|pending_ma"
    assert by_ticker["BBB"]["integrity_flags"] == ""


def test_xlsx_has_an_integrity_flag_column(tmp_path):
    from openpyxl import load_workbook

    rows = [{
        "rank": 1, "ticker": "AAA", "company": "Alpha Co", "composite_score": 0.9,
        "undefined_notes": "", "integrity_flags": "implausible_pe",
        **{col: None for _h, col, _f in METRIC_COLUMNS},
    }]
    out = tmp_path / "t.xlsx"
    write_xlsx(rows, out)
    ws = load_workbook(out).active
    headers = [c.value for c in ws[1]]
    assert any("Integrity" in (h or "") for h in headers)
    flag_idx = next(i for i, h in enumerate(headers) if "Integrity" in (h or ""))
    assert ws[2][flag_idx].value == "implausible_pe"
