"""Tests for SicLookupClient: User-Agent guard, cache, SIC/form-history
parsing, missing-SIC normalization to None, and (WP-2b) the filer-history
operating-company check (the vendor-free fund/ETF detection path).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import responses

from src.fundamentals.errors import ConfigError, FetchError
from src.universe.sic_lookup import (
    SUBMISSIONS_URL_TEMPLATE,
    SicLookupClient,
    parse_submission,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    with (FIXTURES_DIR / name).open("r", encoding="utf-8") as f:
        return json.load(f)


class NoSleepClock:
    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.sleeps.append(seconds)


def make_client(tmp_path, user_agent="Test User test@example.com", **kwargs):
    return SicLookupClient(
        user_agent=user_agent,
        cache_dir=tmp_path,
        sleep_func=kwargs.pop("sleep_func", NoSleepClock()),
        **kwargs,
    )


# --- Construction / config guard --------------------------------------------


def test_missing_user_agent_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        SicLookupClient(user_agent=None, cache_dir=tmp_path)


# --- parse_submission isolation ----------------------------------------------


def test_parse_submission_financial_sic():
    raw = load_fixture("edgar_submissions_financial.json")
    info = parse_submission("9999999901", raw)
    assert info.sic == "6022"
    assert info.recent_form_types == ["10-K", "10-Q", "10-Q"]
    assert info.files_20f_or_40f is False


def test_parse_submission_fpi_form_history():
    raw = load_fixture("edgar_submissions_fpi.json")
    info = parse_submission("9999999902", raw)
    assert info.files_20f_or_40f is True
    assert "20-F" in info.recent_form_types


def test_parse_submission_empty_sic_normalizes_to_none():
    raw = load_fixture("edgar_submissions_unknown_sic.json")
    info = parse_submission("9999999903", raw)
    assert info.sic is None


def test_parse_submission_missing_filings_key_defaults_to_empty():
    info = parse_submission("0000000001", {"sic": "7372"})
    assert info.recent_form_types == []
    assert info.files_20f_or_40f is False


def test_parse_submission_extracts_filing_dates():
    raw = load_fixture("edgar_submissions_financial.json")
    info = parse_submission("9999999901", raw)
    assert info.recent_filing_dates == ["2026-03-01", "2025-11-01", "2025-08-01"]


# --- has_operating_company_filing_since (WP-2b filer-history check) ---------


def test_operating_company_with_recent_10q_passes():
    raw = load_fixture("edgar_submissions_operating_company.json")
    info = parse_submission("9999999910", raw)
    cutoff = date(2025, 1, 8)  # 18mo before 2026-07-08
    assert info.has_operating_company_filing_since(cutoff) is True


def test_fund_pattern_with_stale_10k_fails():
    raw = load_fixture("edgar_submissions_fund_pattern.json")
    info = parse_submission("9999999911", raw)
    cutoff = date(2025, 1, 8)
    # Only 10-K is from 2023-11-15, well before the cutoff; N-CSR/N-Q don't count.
    assert info.has_operating_company_filing_since(cutoff) is False


def test_trust_pattern_no_operating_forms_at_all_fails():
    raw = load_fixture("edgar_submissions_trust_pattern.json")
    info = parse_submission("9999999915", raw)
    cutoff = date(2025, 1, 8)
    assert info.has_operating_company_filing_since(cutoff) is False


def test_malformed_filing_dates_returns_none_not_false():
    raw = load_fixture("edgar_submissions_malformed_filing_dates.json")
    info = parse_submission("9999999916", raw)
    cutoff = date(2025, 1, 8)
    # Mismatched parallel-array lengths -> cannot evaluate -> None, not a
    # guessed True/False (per "never silently drop on missing data").
    assert info.has_operating_company_filing_since(cutoff) is None


def test_empty_filing_history_returns_none():
    info = parse_submission("0000000001", {"sic": "7372"})
    cutoff = date(2025, 1, 8)
    assert info.has_operating_company_filing_since(cutoff) is None


def test_10k_amendment_counts_as_operating_filing():
    raw = {
        "cik": 1,
        "sic": "7372",
        "filings": {"recent": {"form": ["10-K/A"], "filingDate": ["2026-06-01"]}},
    }
    info = parse_submission("0000000001", raw)
    cutoff = date(2025, 1, 8)
    assert info.has_operating_company_filing_since(cutoff) is True


def test_filing_exactly_on_cutoff_date_counts():
    raw = {
        "cik": 1,
        "sic": "7372",
        "filings": {"recent": {"form": ["10-Q"], "filingDate": ["2025-01-08"]}},
    }
    info = parse_submission("0000000001", raw)
    cutoff = date(2025, 1, 8)
    assert info.has_operating_company_filing_since(cutoff) is True


# --- Cache hit/miss ------------------------------------------------------------


@responses.activate
def test_fetch_submission_info_caches(tmp_path):
    fixture = load_fixture("edgar_submissions_financial.json")
    url = SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999901")
    responses.add(responses.GET, url, json=fixture)
    client = make_client(tmp_path)

    d = date(2026, 7, 8)
    first = client.fetch_submission_info(9999999901, fetch_date=d)
    second = client.fetch_submission_info(9999999901, fetch_date=d)

    assert first.sic == "6022"
    assert second.sic == "6022"
    assert len(responses.calls) == 1


@responses.activate
def test_user_agent_sent_on_submission_request(tmp_path):
    fixture = load_fixture("edgar_submissions_financial.json")
    url = SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999901")
    responses.add(responses.GET, url, json=fixture)
    client = make_client(tmp_path, user_agent="Test User test@example.com")
    client.fetch_submission_info(9999999901, fetch_date=date(2026, 7, 8))
    assert responses.calls[0].request.headers["User-Agent"] == "Test User test@example.com"


# --- Batch fetch never drops an issuer ----------------------------------------


@responses.activate
def test_batch_fetch_never_drops_a_failed_issuer(tmp_path):
    ok_url = SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999901")
    bad_url = SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999902")
    responses.add(responses.GET, ok_url, json=load_fixture("edgar_submissions_financial.json"))
    responses.add(responses.GET, bad_url, status=404)

    client = make_client(tmp_path, max_attempts=1)
    outcomes = client.fetch_submission_info_batch(
        {"BANK": 9999999901, "BAD": 9999999902}, fetch_date=date(2026, 7, 8)
    )

    assert len(outcomes) == 2
    by_ticker = {o.ticker: o for o in outcomes}
    assert by_ticker["BANK"].ok is True
    assert by_ticker["BAD"].ok is False
    assert isinstance(by_ticker["BAD"].error, FetchError)
