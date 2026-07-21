"""Integration tests for src.universe.build: end-to-end pipeline wiring with
mocked EDGAR/exchange/frames clients and fake price sources (no real
network), CIK join integrity, missing-data handling, CSV writer, funnel
summary formatting.

WP-2b: fully vendor-free. This mocks company_tickers_exchange.json (exchange
client), EDGAR submissions (SIC + filer history), the XBRL shares frame,
and injects fake yfinance/Stooq price sources — consistent with the
project's "OFFLINE tests only" constraint (the test environment cannot reach
sec.gov, stooq.com, or Yahoo endpoints either).
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import responses

from src.config import load_thresholds
from src.fundamentals.frames_client import FRAMES_URL_TEMPLATE, FramesClient
from src.market.prices import PriceRow
from src.universe.build import build_universe, format_funnel_summary, write_universe_csv
from src.universe.exchange_client import COMPANY_TICKERS_EXCHANGE_URL, ExchangeClient
from src.universe.sic_lookup import SUBMISSIONS_URL_TEMPLATE, SicLookupClient

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FETCH_DATE = date(2026, 7, 8)  # -> most_recent_completed_quarter = (2026, 2)


def load_fixture(name: str):
    with (FIXTURES_DIR / name).open("r", encoding="utf-8") as f:
        return json.load(f)


class NoSleepClock:
    def __call__(self, seconds: float) -> None:
        pass


EXCHANGE_PAYLOAD = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [9999999910, "Synthetic Operating Co", "OPCO", "Nasdaq"],
        [9999999911, "Synthetic Fund Co", "FUNDCO", "NYSE"],
        [9999999915, "Synthetic Trust Co", "TRUSTCO", "NYSE"],
    ],
}


class FakeBatchPriceSource:
    def __init__(self, rows_by_yf_ticker):
        self._rows = rows_by_yf_ticker

    def fetch_batch(self, yfinance_tickers):
        return {t: self._rows.get(t) for t in yfinance_tickers}


class FakeFallbackPriceSource:
    def __init__(self, rows_by_sec_ticker=None):
        self._rows = rows_by_sec_ticker or {}

    def fetch_one(self, sec_ticker):
        return self._rows.get(sec_ticker)


def _mock_common_endpoints():
    responses.add(responses.GET, COMPANY_TICKERS_EXCHANGE_URL, json=EXCHANGE_PAYLOAD)
    responses.add(
        responses.GET,
        SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999910"),
        json=load_fixture("edgar_submissions_operating_company.json"),
    )
    responses.add(
        responses.GET,
        SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999911"),
        json=load_fixture("edgar_submissions_fund_pattern.json"),
    )
    responses.add(
        responses.GET,
        SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999915"),
        json=load_fixture("edgar_submissions_trust_pattern.json"),
    )


@responses.activate
def test_build_universe_end_to_end_joins_and_excludes(tmp_path):
    _mock_common_endpoints()

    # Only OPCO survives pre-market stages (FUNDCO excluded at reits_bdcs
    # via SIC 6726, TRUSTCO excluded at filer_type) -> only OPCO's CIK
    # should ever hit the shares-frame / price fetch.
    frames_url = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    responses.add(responses.GET, frames_url, json=load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json"))

    exchange_client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "exchange", sleep_func=NoSleepClock()
    )
    sic_client = SicLookupClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "submissions", sleep_func=NoSleepClock()
    )
    frames_client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "frames", sleep_func=NoSleepClock()
    )
    price_batch = FakeBatchPriceSource({"OPCO": PriceRow("OPCO", "OPCO", 12.0, "2026-07-08", "yfinance")})
    price_fallback = FakeFallbackPriceSource()

    config = load_thresholds()
    rows, funnel, dq_notes, fetch_failures = build_universe(
        exchange_client, sic_client, frames_client, price_batch, price_fallback, config, fetch_date=FETCH_DATE
    )

    assert len(rows) == 3  # CIK join integrity: every input ticker produces one row
    by_ticker = {r.ticker: r for r in rows}

    assert by_ticker["FUNDCO"].excluded is True
    assert by_ticker["FUNDCO"].exclusion_stage == "reits_bdcs"  # SIC 6726 fires first

    assert by_ticker["TRUSTCO"].excluded is True
    assert by_ticker["TRUSTCO"].exclusion_stage == "filer_type"

    assert by_ticker["OPCO"].excluded is False
    assert by_ticker["OPCO"].market_cap == 25_000_000.0 * 12.0
    assert by_ticker["OPCO"].price_source == "yfinance"
    assert by_ticker["OPCO"].shares_frame_used == "CY2026Q1I"

    assert fetch_failures == []


@responses.activate
def test_build_universe_never_prices_excluded_names(tmp_path):
    # No frames/price mock registered for FUNDCO/TRUSTCO's CIKs at all —
    # if build_universe() tried to fetch shares/price for them, this test
    # would fail with a connection error from `responses` (strict mock:
    # unregistered URL calls raise). Only OPCO's price/frame call is mocked.
    _mock_common_endpoints()
    frames_url = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    responses.add(responses.GET, frames_url, json=load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json"))

    exchange_client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "exchange", sleep_func=NoSleepClock()
    )
    sic_client = SicLookupClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "submissions", sleep_func=NoSleepClock()
    )
    frames_client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "frames", sleep_func=NoSleepClock()
    )
    price_batch = FakeBatchPriceSource({"OPCO": PriceRow("OPCO", "OPCO", 12.0, "2026-07-08", "yfinance")})
    price_fallback = FakeFallbackPriceSource()

    config = load_thresholds()
    # No exception raised -> only OPCO's CIK was ever fetched (frames call
    # only has OPCO's data, and fetch_shares_outstanding only requests the
    # survivor CIK list, exactly one HTTP call for the frame regardless of
    # how many survivors there are, since it's one frame call not per-CIK).
    rows, funnel, dq_notes, fetch_failures = build_universe(
        exchange_client, sic_client, frames_client, price_batch, price_fallback, config, fetch_date=FETCH_DATE
    )
    # Exactly one frames HTTP call total (batched, not per-survivor).
    frame_calls = [c for c in responses.calls if "frames" in c.request.url]
    assert len(frame_calls) == 1


@responses.activate
def test_build_universe_price_fetch_failure_surfaced_not_dropped(tmp_path):
    _mock_common_endpoints()
    frames_url = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    responses.add(responses.GET, frames_url, json=load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json"))

    exchange_client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "exchange", sleep_func=NoSleepClock()
    )
    sic_client = SicLookupClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "submissions", sleep_func=NoSleepClock()
    )
    frames_client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "frames", sleep_func=NoSleepClock()
    )
    # Both yfinance and Stooq fail to produce a price for OPCO.
    price_batch = FakeBatchPriceSource({"OPCO": None})
    price_fallback = FakeFallbackPriceSource({})

    config = load_thresholds()
    rows, funnel, dq_notes, fetch_failures = build_universe(
        exchange_client, sic_client, frames_client, price_batch, price_fallback, config, fetch_date=FETCH_DATE
    )

    by_ticker = {r.ticker: r for r in rows}
    # Row retained (never silently dropped), market_cap None, surfaced as a
    # data-quality note by the market_cap stage, and as a fetch failure.
    assert by_ticker["OPCO"].excluded is False  # not excluded on missing market_cap alone
    assert by_ticker["OPCO"].market_cap is None
    assert any("OPCO" in note for note in fetch_failures)
    assert any("market_cap" in note and "OPCO" in note for note in dq_notes)


@responses.activate
def test_build_universe_surfaces_submission_fetch_failure_without_dropping_row(tmp_path):
    responses.add(responses.GET, COMPANY_TICKERS_EXCHANGE_URL, json=EXCHANGE_PAYLOAD)
    responses.add(
        responses.GET,
        SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999910"),
        json=load_fixture("edgar_submissions_operating_company.json"),
    )
    # FUNDCO submissions fetch fails
    responses.add(responses.GET, SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999911"), status=404)
    responses.add(
        responses.GET,
        SUBMISSIONS_URL_TEMPLATE.format(cik10="9999999915"),
        json=load_fixture("edgar_submissions_trust_pattern.json"),
    )
    frames_url = FRAMES_URL_TEMPLATE.format(year=2026, quarter=2)
    responses.add(responses.GET, frames_url, json=load_fixture("xbrl_frames_shares_CY2026Q1I_sample.json"))

    exchange_client = ExchangeClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "exchange", sleep_func=NoSleepClock()
    )
    sic_client = SicLookupClient(
        user_agent="Test User test@example.com",
        cache_dir=tmp_path / "submissions",
        max_attempts=1,
        sleep_func=NoSleepClock(),
    )
    frames_client = FramesClient(
        user_agent="Test User test@example.com", cache_dir=tmp_path / "frames", sleep_func=NoSleepClock()
    )
    price_batch = FakeBatchPriceSource({"OPCO": PriceRow("OPCO", "OPCO", 12.0, "2026-07-08", "yfinance")})
    price_fallback = FakeFallbackPriceSource()

    config = load_thresholds()
    rows, funnel, dq_notes, fetch_failures = build_universe(
        exchange_client, sic_client, frames_client, price_batch, price_fallback, config, fetch_date=FETCH_DATE
    )

    assert len(rows) == 3
    by_ticker = {r.ticker: r for r in rows}
    assert by_ticker["FUNDCO"].excluded is True
    assert by_ticker["FUNDCO"].exclusion_stage == "fetch_failure"
    assert any("FUNDCO" in note for note in fetch_failures)


# --- CSV writer ----------------------------------------------------------------


def test_write_universe_csv_has_expected_columns(tmp_path):
    from src.universe.exclusions import UniverseRow

    row = UniverseRow(
        ticker="TEST", cik="0000000001", name="Test Co", exchange="NASDAQ",
        sic="7372", market_cap=250_000_000.0, as_of="2026-07-08",
    )
    out_path = tmp_path / "universe.csv"
    write_universe_csv([row], path=out_path)

    with out_path.open() as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    assert reader.fieldnames == [
        "ticker", "cik", "name", "exchange", "sic", "market_cap",
        "as_of", "excluded", "exclusion_reason", "is_multi_class_shares",
        "shares_frame_used", "price_source", "price_as_of",
    ]
    assert rows[0]["ticker"] == "TEST"
    assert rows[0]["excluded"] == "False"


# --- Funnel summary formatting --------------------------------------------------


def test_format_funnel_summary_includes_all_sections():
    from src.universe.exclusions import FunnelStage

    funnel = [
        FunnelStage(stage="starting_universe", excluded_this_stage=0, remaining_after_stage=10),
        FunnelStage(stage="exchange", excluded_this_stage=2, remaining_after_stage=8),
    ]
    text = format_funnel_summary(funnel, ["dq note 1"], ["fetch failure 1"])
    assert "starting_universe" in text
    assert "exchange" in text
    assert "dq note 1" in text
    assert "fetch failure 1" in text
