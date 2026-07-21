"""Tests for EdgarClient: User-Agent presence, cache hit/miss integration,
retry/backoff, malformed JSON, structured errors on batch fetch.

Uses `responses` to mock HTTP so these tests run fully offline, and the
committed fixtures in tests/fixtures/ (real SEC companyfacts payloads,
trimmed to a few concepts/years) to keep mocked responses realistic.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import responses

from src.fundamentals.edgar_client import (
    COMPANY_FACTS_URL_TEMPLATE,
    COMPANY_TICKERS_URL,
    EdgarClient,
)
from src.fundamentals.errors import ConfigError, FetchError

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    with (FIXTURES_DIR / name).open("r", encoding="utf-8") as f:
        return json.load(f)


class NoSleepClock:
    """Records sleep calls without actually sleeping, so retry/backoff tests
    are fast and deterministic."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.sleeps.append(seconds)


def make_client(tmp_path, user_agent="Test User test@example.com", **kwargs):
    return EdgarClient(
        user_agent=user_agent,
        cache_dir=tmp_path,
        sleep_func=kwargs.pop("sleep_func", NoSleepClock()),
        **kwargs,
    )


# --- Construction / config guard -------------------------------------------


def test_missing_user_agent_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        EdgarClient(user_agent=None, cache_dir=tmp_path)


def test_blank_user_agent_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        EdgarClient(user_agent="   ", cache_dir=tmp_path)


# --- User-Agent presence on every request -----------------------------------


@responses.activate
def test_user_agent_sent_on_company_tickers_request(tmp_path):
    responses.add(responses.GET, COMPANY_TICKERS_URL, json={"0": {"cik_str": 1, "ticker": "A"}})
    client = make_client(tmp_path, user_agent="Test User test@example.com")
    client.fetch_company_tickers(fetch_date=date(2026, 7, 8))
    assert len(responses.calls) == 1
    assert responses.calls[0].request.headers["User-Agent"] == "Test User test@example.com"


@responses.activate
def test_user_agent_sent_on_companyfacts_request(tmp_path):
    fixture = load_fixture("companyfacts_FIZZ_CIK0000069891.json")
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    responses.add(responses.GET, url, json=fixture)
    client = make_client(tmp_path, user_agent="Test User test@example.com")
    client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 8))
    assert responses.calls[0].request.headers["User-Agent"] == "Test User test@example.com"


@responses.activate
def test_user_agent_sent_on_every_retry_attempt(tmp_path):
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    responses.add(responses.GET, url, status=503)
    responses.add(responses.GET, url, status=503)
    responses.add(responses.GET, url, json=load_fixture("companyfacts_FIZZ_CIK0000069891.json"))
    client = make_client(tmp_path, user_agent="Test User test@example.com", max_attempts=5)
    client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 8))
    assert len(responses.calls) == 3
    for call in responses.calls:
        assert call.request.headers["User-Agent"] == "Test User test@example.com"


# --- Cache hit/miss behavior (integration through the client) --------------


@responses.activate
def test_second_call_same_day_is_cache_hit_no_http(tmp_path):
    fixture = load_fixture("companyfacts_FIZZ_CIK0000069891.json")
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    responses.add(responses.GET, url, json=fixture)
    client = make_client(tmp_path)

    d = date(2026, 7, 8)
    first = client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=d)
    second = client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=d)

    assert first == fixture
    assert second == fixture
    assert len(responses.calls) == 1  # never re-fetched same day


@responses.activate
def test_different_day_is_cache_miss_refetches(tmp_path):
    fixture = load_fixture("companyfacts_FIZZ_CIK0000069891.json")
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    responses.add(responses.GET, url, json=fixture)
    responses.add(responses.GET, url, json=fixture)
    client = make_client(tmp_path)

    client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 8))
    client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 9))

    assert len(responses.calls) == 2


# --- Retry with backoff on 429/5xx ------------------------------------------


@responses.activate
def test_retries_on_429_then_succeeds(tmp_path):
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    responses.add(responses.GET, url, status=429)
    responses.add(responses.GET, url, json=load_fixture("companyfacts_FIZZ_CIK0000069891.json"))
    sleep = NoSleepClock()
    client = make_client(tmp_path, sleep_func=sleep, max_attempts=5)
    data = client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 8))
    assert data["cik"] == 69891
    assert len(sleep.sleeps) == 1  # one backoff sleep before the successful retry


@responses.activate
def test_exhausts_retries_raises_fetch_error(tmp_path):
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    for _ in range(5):
        responses.add(responses.GET, url, status=503)
    client = make_client(tmp_path, max_attempts=5)
    with pytest.raises(FetchError) as exc_info:
        client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 8))
    assert exc_info.value.status_code == 503
    assert exc_info.value.ticker == "FIZZ"
    assert exc_info.value.attempts == 5


@responses.activate
def test_non_retryable_status_fails_immediately(tmp_path):
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    responses.add(responses.GET, url, status=404)
    client = make_client(tmp_path, max_attempts=5)
    with pytest.raises(FetchError) as exc_info:
        client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 8))
    assert exc_info.value.status_code == 404
    assert exc_info.value.attempts == 1  # no retries for a non-retryable status


# --- Malformed JSON handling -------------------------------------------------


@responses.activate
def test_malformed_json_raises_fetch_error_not_silent(tmp_path):
    url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    responses.add(
        responses.GET, url, body="{not valid json", status=200, content_type="application/json"
    )
    client = make_client(tmp_path)
    with pytest.raises(FetchError) as exc_info:
        client.fetch_company_facts(69891, ticker="FIZZ", fetch_date=date(2026, 7, 8))
    assert "malformed JSON" in exc_info.value.reason


# --- Fail loud, never silently skip an issuer (batch fetch) -----------------


@responses.activate
def test_batch_fetch_never_drops_a_failed_issuer(tmp_path):
    fizz_url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    smpl_url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0001702744")
    responses.add(responses.GET, fizz_url, json=load_fixture("companyfacts_FIZZ_CIK0000069891.json"))
    responses.add(responses.GET, smpl_url, status=404)

    client = make_client(tmp_path, max_attempts=2)
    outcomes = client.fetch_company_facts_batch(
        {"FIZZ": 69891, "SMPL": 1702744}, fetch_date=date(2026, 7, 8)
    )

    assert len(outcomes) == 2  # every input ticker gets an outcome
    by_key = {o.key: o for o in outcomes}
    assert by_key["FIZZ"].ok is True
    assert by_key["SMPL"].ok is False
    assert isinstance(by_key["SMPL"].error, FetchError)
    assert by_key["SMPL"].error.status_code == 404


@responses.activate
def test_batch_fetch_continues_after_one_failure(tmp_path):
    """A failure on issuer 1 must not abort fetching issuer 2 — this is the
    concrete behavior "never silently skip an issuer" depends on."""
    fizz_url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000069891")
    hain_url = COMPANY_FACTS_URL_TEMPLATE.format(cik10="0000910406")
    responses.add(responses.GET, fizz_url, status=500)
    responses.add(responses.GET, hain_url, json=load_fixture("companyfacts_HAIN_CIK0000910406.json"))

    client = make_client(tmp_path, max_attempts=1)
    outcomes = client.fetch_company_facts_batch(
        {"FIZZ": 69891, "HAIN": 910406}, fetch_date=date(2026, 7, 8)
    )

    by_key = {o.key: o for o in outcomes}
    assert by_key["FIZZ"].ok is False
    assert by_key["HAIN"].ok is True
    assert by_key["HAIN"].data["cik"] == 910406
