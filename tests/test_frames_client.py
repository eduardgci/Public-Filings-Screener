"""Tests for FramesClient / parse_frame (WP-2b item 2, fetch+cache+parse layer).

Aggregation/fallback policy is tested separately in tests/test_shares.py —
this file only covers the raw fetch/cache/parse mechanics, same split as
exchange_client vs. exclusions.py.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import responses

from src.fundamentals.errors import ConfigError, FetchError
from src.fundamentals.frames_client import FRAMES_URL_TEMPLATE, FramesClient, parse_frame

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    with (FIXTURES_DIR / name).open("r", encoding="utf-8") as f:
        return json.load(f)


class NoSleepClock:
    def __call__(self, seconds: float) -> None:
        pass


# --- Construction / config guard --------------------------------------------


def test_missing_user_agent_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        FramesClient(user_agent=None, cache_dir=tmp_path)


# --- parse_frame isolation ----------------------------------------------------


def test_parse_frame_basic():
    raw = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    frame = parse_frame(raw)
    assert frame.frame_label == "CY2026Q1I"
    assert frame.unit == "shares"
    assert len(frame.facts) == 3


def test_parse_frame_multi_class_same_cik_two_facts():
    raw = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    frame = parse_frame(raw)
    dual_class_facts = [f for f in frame.facts if f.cik == "9999999912"]
    assert len(dual_class_facts) == 2
    assert {f.value for f in dual_class_facts} == {8000000.0, 2000000.0}


def test_parse_frame_missing_data_key_raises_fetch_error():
    with pytest.raises(FetchError):
        parse_frame({"ccp": "CY2026Q1I", "uom": "shares"})


def test_parse_frame_tolerates_row_noise():
    raw = {
        "ccp": "CY2026Q1I",
        "uom": "shares",
        "data": [
            {"cik": 123, "val": 1000, "entityName": "Good Co", "end": "2026-01-01"},
            {"cik": None, "val": 500, "entityName": "Bad CIK"},  # skipped
            {"cik": 456, "val": None, "entityName": "Bad Val"},  # skipped
        ],
    }
    frame = parse_frame(raw)
    assert len(frame.facts) == 1
    assert frame.facts[0].cik == "0000000123"


# --- Cache hit/miss + URL construction ---------------------------------------


@responses.activate
def test_fetch_shares_frame_raw_caches_after_first_call(tmp_path):
    fixture = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    url = FRAMES_URL_TEMPLATE.format(year=2026, quarter=1)
    responses.add(responses.GET, url, json=fixture)
    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )

    d = date(2026, 7, 8)
    first = client.fetch_shares_frame_raw(2026, 1, fetch_date=d)
    second = client.fetch_shares_frame_raw(2026, 1, fetch_date=d)

    assert first == fixture
    assert second == fixture
    assert len(responses.calls) == 1


@responses.activate
def test_fetch_shares_frame_parses(tmp_path):
    fixture = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    url = FRAMES_URL_TEMPLATE.format(year=2026, quarter=1)
    responses.add(responses.GET, url, json=fixture)
    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    frame = client.fetch_shares_frame(2026, 1, fetch_date=date(2026, 7, 8))
    assert frame.frame_label == "CY2026Q1I"


def test_invalid_quarter_raises_value_error(tmp_path):
    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    with pytest.raises(ValueError):
        client.fetch_shares_frame_raw(2026, 5, fetch_date=date(2026, 7, 8))


@responses.activate
def test_different_quarters_use_different_cache_keys(tmp_path):
    fixture_q1 = load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json")
    fixture_q4 = load_fixture("xbrl_frames_shares_CY2025Q4I_sample.json")
    url_q1 = FRAMES_URL_TEMPLATE.format(year=2026, quarter=1)
    url_q4 = FRAMES_URL_TEMPLATE.format(year=2025, quarter=4)
    responses.add(responses.GET, url_q1, json=fixture_q1)
    responses.add(responses.GET, url_q4, json=fixture_q4)
    client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    d = date(2026, 7, 8)
    q1 = client.fetch_shares_frame_raw(2026, 1, fetch_date=d)
    q4 = client.fetch_shares_frame_raw(2025, 4, fetch_date=d)
    assert q1 != q4
    assert len(responses.calls) == 2
