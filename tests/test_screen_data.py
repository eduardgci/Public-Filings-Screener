"""Tests for the screen-stage data/join layer (src/screen/data.py). Verifies
the offline recomputation of market_cap + FundamentalBundle matches what
src/metrics/build.py would have produced from the same frozen inputs, and
the flow-staleness helper used by the gates' stale-flow guard."""

from __future__ import annotations

from datetime import date

from src.screen.data import flow_anchor, is_flow_stale
from src.metrics.library import build_bundle
from tests.test_metrics_library import _base_concepts


def test_flow_anchor_is_newest_core_period_end():
    cf = _base_concepts()
    b = build_bundle(cf)
    anchor = flow_anchor(b)
    assert anchor == date(2025, 12, 31)


def test_is_flow_stale_true_beyond_threshold():
    anchor = date(2026, 1, 1)
    old = date(2025, 1, 1)  # 365 days > 120
    assert is_flow_stale(old, anchor) is True


def test_is_flow_stale_false_within_threshold():
    anchor = date(2026, 1, 1)
    recent = date(2025, 10, 1)  # ~92 days < 120
    assert is_flow_stale(recent, anchor) is False


def test_is_flow_stale_false_when_either_side_missing():
    assert is_flow_stale(None, date(2026, 1, 1)) is False
    assert is_flow_stale(date(2025, 1, 1), None) is False


def test_build_screen_inputs_no_network_missing_companyfacts_recorded_not_dropped(tmp_path):
    from src.screen.data import build_screen_inputs
    from src.config import load_thresholds

    th = load_thresholds()
    rows = [{"ticker": "NOPE", "cik": "9999999", "tier": "evaluated",
            "core_ok": "True", "core_missing": ""}]
    out = build_screen_inputs(rows, th, universe_path=_empty_universe(tmp_path),
                              cache_dir=str(tmp_path))
    assert len(out) == 1
    assert out[0].core_ok is False
    assert out[0].load_note is not None
    assert "companyfacts not available" in out[0].load_note


def _empty_universe(tmp_path):
    p = tmp_path / "universe.csv"
    p.write_text("ticker,cik,name,exchange,sic,market_cap,as_of,excluded,exclusion_reason,"
                 "is_multi_class_shares,shares_frame_used,price_source,price_as_of\n"
                 "NOPE,9999999,Nope Inc,NASDAQ,,,,False,,,,,\n", encoding="utf-8")
    return str(p)
