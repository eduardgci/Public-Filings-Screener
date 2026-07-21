"""Tests for src.market.shares: quarter selection, one-quarter fallback,
multi-class summing (WP-2b item 2 policy layer, on top of FramesClient's
fetch+parse).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import responses

from src.fundamentals.frames_client import FRAMES_URL_TEMPLATE, FramesClient
from src.market.shares import (
    aggregate_shares_by_cik,
    fetch_shares_outstanding,
    most_recent_completed_quarter,
    previous_quarter,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    with (FIXTURES_DIR / name).open("r", encoding="utf-8") as f:
        return json.load(f)


class NoSleepClock:
    def __call__(self, seconds: float) -> None:
        pass


# --- Quarter arithmetic --------------------------------------------------------


def test_most_recent_completed_quarter_mid_q3():
    # 2026-07-08 falls in Q3 2026 -> most recent COMPLETED quarter is Q2 2026.
    assert most_recent_completed_quarter(date(2026, 7, 8)) == (2026, 2)


def test_most_recent_completed_quarter_early_q1_wraps_to_prior_year_q4():
    assert most_recent_completed_quarter(date(2026, 1, 15)) == (2025, 4)


def test_previous_quarter_wraps_year():
    assert previous_quarter(2026, 1) == (2025, 4)


def test_previous_quarter_normal():
    assert previous_quarter(2026, 3) == (2026, 2)


# --- Multi-class aggregation ---------------------------------------------------


def test_aggregate_sums_multi_class_shares():
    from src.fundamentals.frames_client import parse_frame

    raw = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    frame = parse_frame(raw)
    by_cik = aggregate_shares_by_cik(frame)

    dual = by_cik["9999999912"]
    assert dual.shares == 10_000_000.0  # 8,000,000 + 2,000,000
    assert dual.is_multi_class is True
    assert dual.class_count == 2

    single = by_cik["9999999910"]
    assert single.shares == 25_000_000.0
    assert single.is_multi_class is False
    assert single.class_count == 1


# --- fetch_shares_outstanding: fallback + notes --------------------------------


@responses.activate
def test_fetch_shares_outstanding_uses_primary_frame_when_present(tmp_path):
    fixture_q2 = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    # Relabel as if it were the Q2 primary frame for this test's as_of date;
    # content/shape is what matters, not the literal label match to the URL.
    url_primary = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    responses.add(responses.GET, url_primary, json=fixture_q2)

    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    as_of = date(2026, 7, 8)  # -> most_recent_completed_quarter = (2026, 2)
    results, notes = fetch_shares_outstanding(client, ["9999999910"], as_of=as_of, fetch_date=as_of)

    assert results["9999999910"].shares == 25_000_000.0
    assert len(responses.calls) == 1  # no fallback call needed
    assert not any("fallback" in n for n in notes)


@responses.activate
def test_fetch_shares_outstanding_falls_back_one_quarter(tmp_path):
    fixture_primary = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")  # missing CIK 9999999913
    fixture_fallback = load_fixture("xbrl_frames_shares_CY2025Q4I_sample.json")  # has CIK 9999999913

    url_primary = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    url_fallback = FRAMES_URL_TEMPLATE.format(year=2026, quarter=1)
    responses.add(responses.GET, url_primary, json=fixture_primary)
    responses.add(responses.GET, url_fallback, json=fixture_fallback)

    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    as_of = date(2026, 7, 8)
    results, notes = fetch_shares_outstanding(
        client, ["9999999910", "9999999913"], as_of=as_of, fetch_date=as_of
    )

    assert results["9999999910"].shares == 25_000_000.0  # from primary
    assert results["9999999913"].shares == 12_000_000.0  # from fallback
    assert any("fallback" in n and "9999999913" in n for n in notes)


@responses.activate
def test_fetch_shares_outstanding_missing_from_both_surfaced_not_dropped(tmp_path):
    fixture_primary = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    fixture_fallback = load_fixture("xbrl_frames_shares_CY2025Q4I_sample.json")

    url_primary = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    url_fallback = FRAMES_URL_TEMPLATE.format(year=2026, quarter=1)
    responses.add(responses.GET, url_primary, json=fixture_primary)
    responses.add(responses.GET, url_fallback, json=fixture_fallback)

    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    as_of = date(2026, 7, 8)
    results, notes = fetch_shares_outstanding(client, ["0000000001"], as_of=as_of, fetch_date=as_of)

    # Never silently dropped: a result entry exists even when shares are
    # missing from both the primary and fallback frame.
    assert "0000000001" in results
    assert results["0000000001"].shares is None
    assert any("0000000001" in n and "both" in n for n in notes)


@responses.activate
def test_fetch_shares_outstanding_flags_multi_class_in_notes(tmp_path):
    fixture_primary = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    url_primary = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    responses.add(responses.GET, url_primary, json=fixture_primary)

    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    as_of = date(2026, 7, 8)
    results, notes = fetch_shares_outstanding(client, ["9999999912"], as_of=as_of, fetch_date=as_of)

    assert results["9999999912"].is_multi_class is True
    assert any("multi-class" in n and "9999999912" in n for n in notes)
