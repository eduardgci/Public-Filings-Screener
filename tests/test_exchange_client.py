"""Tests for ExchangeClient / parse_company_tickers_exchange (WP-2b item 1).

Mirrors tests/test_edgar_client.py's pattern (responses-mocked HTTP,
offline) against the SYNTHETIC company_tickers_exchange_sample.json fixture.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import responses

from src.fundamentals.errors import ConfigError, FetchError
from src.universe.exchange_client import (
    COMPANY_TICKERS_EXCHANGE_URL,
    ExchangeClient,
    parse_company_tickers_exchange,
)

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
        ExchangeClient(user_agent=None, cache_dir=tmp_path)


def test_blank_user_agent_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        ExchangeClient(user_agent="   ", cache_dir=tmp_path)


# --- parse_company_tickers_exchange isolation --------------------------------


def test_parse_basic_rows():
    raw = load_fixture("company_tickers_exchange_sample.json")
    listings = parse_company_tickers_exchange(raw)
    by_ticker = {l.ticker: l for l in listings}

    assert by_ticker["SYNSC"].cik == "9999999910"
    assert by_ticker["SYNSC"].name == "Synthetic Small Cap Co"
    assert by_ticker["SYNSC"].exchange == "Nasdaq"


def test_parse_empty_exchange_normalizes_to_none():
    raw = load_fixture("company_tickers_exchange_sample.json")
    listings = parse_company_tickers_exchange(raw)
    by_ticker = {l.ticker: l for l in listings}
    assert by_ticker["SYNNOEX"].exchange is None


def test_parse_dual_class_produces_two_rows_same_cik():
    raw = load_fixture("company_tickers_exchange_sample.json")
    listings = parse_company_tickers_exchange(raw)
    dual_class = [l for l in listings if l.cik == "9999999912"]
    assert len(dual_class) == 2
    assert {l.ticker for l in dual_class} == {"SYNDCA", "SYNDCB"}


def test_parse_missing_fields_key_raises_fetch_error():
    with pytest.raises(FetchError):
        parse_company_tickers_exchange({"data": []})


def test_parse_missing_data_key_raises_fetch_error():
    with pytest.raises(FetchError):
        parse_company_tickers_exchange({"fields": ["cik", "name", "ticker", "exchange"]})


def test_parse_wrong_field_names_raises_fetch_error():
    with pytest.raises(FetchError):
        parse_company_tickers_exchange({"fields": ["cik", "name"], "data": [[1, "X"]]})


def test_parse_tolerates_malformed_row_noise():
    raw = {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [
            [123, "Good Co", "GOOD", "NYSE"],
            [None, "Bad CIK", "BADCIK", "NYSE"],  # missing cik -> skipped
            [456, "Bad Ticker", None, "NYSE"],  # missing ticker -> skipped
            ["not-a-cik", "Bad CIK format", "BADFMT", "NYSE"],  # non-numeric cik -> skipped
        ],
    }
    listings = parse_company_tickers_exchange(raw)
    assert len(listings) == 1
    assert listings[0].ticker == "GOOD"


# --- Cache hit/miss via fetch_company_tickers_exchange -----------------------


@responses.activate
def test_fetch_caches_after_first_call(tmp_path):
    fixture = load_fixture("company_tickers_exchange_sample.json")
    responses.add(responses.GET, COMPANY_TICKERS_EXCHANGE_URL, json=fixture)
    client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )

    d = date(2026, 7, 8)
    first = client.fetch_company_tickers_exchange(fetch_date=d)
    second = client.fetch_company_tickers_exchange(fetch_date=d)

    assert first == fixture
    assert second == fixture
    assert len(responses.calls) == 1


@responses.activate
def test_fetch_sends_user_agent_header(tmp_path):
    fixture = load_fixture("company_tickers_exchange_sample.json")
    responses.add(responses.GET, COMPANY_TICKERS_EXCHANGE_URL, json=fixture)
    client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    client.fetch_company_tickers_exchange(fetch_date=date(2026, 7, 8))
    assert responses.calls[0].request.headers["User-Agent"] == "Test User test@example.com"


@responses.activate
def test_fetch_listings_returns_parsed_rows(tmp_path):
    fixture = load_fixture("company_tickers_exchange_sample.json")
    responses.add(responses.GET, COMPANY_TICKERS_EXCHANGE_URL, json=fixture)
    client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=NoSleepClock()
    )
    listings = client.fetch_listings(fetch_date=date(2026, 7, 8))
    assert any(l.ticker == "SYNSC" for l in listings)


@responses.activate
def test_fetch_retries_on_503(tmp_path):
    fixture = load_fixture("company_tickers_exchange_sample.json")
    responses.add(responses.GET, COMPANY_TICKERS_EXCHANGE_URL, status=503)
    responses.add(responses.GET, COMPANY_TICKERS_EXCHANGE_URL, json=fixture)
    sleep = NoSleepClock()
    client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path, sleep_func=sleep, max_attempts=5
    )
    data = client.fetch_company_tickers_exchange(fetch_date=date(2026, 7, 8))
    assert data == fixture
