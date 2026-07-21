"""Tests for src.market.prices (WP-2b item 3): yfinance batch primary,
Stooq per-name fallback, provenance (source + as-of) on every row.

yfinance.download() itself is never called in this test suite (this
test environment cannot reach Yahoo endpoints, and yfinance may not even be
installed in every test environment) — YfinanceBatchSource takes an
injectable `downloader` callable, so tests substitute a fake that returns
a minimal pandas-DataFrame-like object without importing the real
`yfinance` package. Stooq is tested against the real HTTP-mocking pattern
(`responses`) used everywhere else in this suite, using the SYNTHETIC CSV
fixtures.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
import responses

from src.fundamentals.errors import FetchError
from src.market.prices import (
    STOOQ_URL_TEMPLATE,
    PriceRow,
    StooqSource,
    YfinanceBatchSource,
    fetch_prices,
    parse_stooq_csv,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_csv_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


# --- parse_stooq_csv isolation -------------------------------------------------


def test_parse_stooq_csv_valid_quote():
    csv_text = load_csv_fixture("stooq_quote_sample.csv")
    row = parse_stooq_csv("SYNSC", "synsc.us", csv_text)
    assert row is not None
    assert row.close == 12.40
    assert row.as_of == "2026-07-08"
    assert row.source == "stooq"
    assert row.sec_ticker == "SYNSC"
    assert row.vendor_symbol == "synsc.us"


def test_parse_stooq_csv_no_data_returns_none():
    csv_text = load_csv_fixture("stooq_quote_no_data_sample.csv")
    row = parse_stooq_csv("UNKNOWNSYM", "unknownsym.us", csv_text)
    assert row is None


def test_parse_stooq_csv_empty_returns_none():
    row = parse_stooq_csv("X", "x.us", "")
    assert row is None


# --- StooqSource: HTTP mocked --------------------------------------------------


@responses.activate
def test_stooq_source_fetch_one_success():
    url = STOOQ_URL_TEMPLATE.format(symbol="synsc.us")
    responses.add(responses.GET, url, body=load_csv_fixture("stooq_quote_sample.csv"))
    source = StooqSource()
    row = source.fetch_one("SYNSC")
    assert row is not None
    assert row.close == 12.40
    assert row.source == "stooq"


@responses.activate
def test_stooq_source_fetch_one_no_data():
    url = STOOQ_URL_TEMPLATE.format(symbol="unknownsym.us")
    responses.add(responses.GET, url, body=load_csv_fixture("stooq_quote_no_data_sample.csv"))
    source = StooqSource()
    row = source.fetch_one("UNKNOWNSYM")
    assert row is None


@responses.activate
def test_stooq_source_fetch_one_http_error_raises_fetch_error():
    url = STOOQ_URL_TEMPLATE.format(symbol="synsc.us")
    responses.add(responses.GET, url, status=500)
    source = StooqSource()
    with pytest.raises(FetchError):
        source.fetch_one("SYNSC")


@responses.activate
def test_stooq_source_uses_mapped_symbol_for_dot_ticker():
    url = STOOQ_URL_TEMPLATE.format(symbol="brk-b.us")
    responses.add(responses.GET, url, body=load_csv_fixture("stooq_quote_sample.csv"))
    source = StooqSource()
    source.fetch_one("BRK.B")
    assert "brk-b.us" in responses.calls[0].request.url


# --- YfinanceBatchSource: injected fake downloader -----------------------------


class FakeSingleTickerFrame:
    """Minimal stand-in for the DataFrame yfinance.download() returns when
    given exactly one ticker (flat columns, no MultiIndex)."""

    def __init__(self, closes: list[float]):
        self._df = pd.DataFrame({"Close": closes})

    def __getattr__(self, item):
        return getattr(self._df, item)

    def __len__(self):
        return len(self._df)

    def __getitem__(self, key):
        return self._df[key]

    @property
    def columns(self):
        return self._df.columns


def fake_downloader_factory(close_by_ticker: dict[str, float | None], n_tickers: int):
    """Builds a fake yfinance.download()-shaped callable. For n_tickers > 1
    returns a MultiIndex-columned DataFrame (ticker, field); for exactly 1
    ticker returns flat columns — matching yfinance's actual documented
    shape difference so _extract_yfinance_close's branching is exercised
    faithfully."""

    def _downloader(tickers, **kwargs):
        if n_tickers == 1:
            t = tickers[0] if isinstance(tickers, list) else tickers
            close = close_by_ticker.get(t)
            if close is None:
                return pd.DataFrame({"Close": []})
            return pd.DataFrame({"Close": [close]})
        # Multi-ticker: build MultiIndex columns (ticker, field)
        data = {}
        for t in tickers:
            close = close_by_ticker.get(t)
            data[(t, "Close")] = [close] if close is not None else [float("nan")]
        df = pd.DataFrame(data)
        df.columns = pd.MultiIndex.from_tuples(df.columns)
        return df

    return _downloader


def test_yfinance_batch_source_single_ticker():
    downloader = fake_downloader_factory({"AAPL": 200.5}, n_tickers=1)
    source = YfinanceBatchSource(downloader=downloader, as_of=date(2026, 7, 8))
    results = source.fetch_batch(["AAPL"])
    assert results["AAPL"] is not None
    assert results["AAPL"].close == 200.5
    assert results["AAPL"].source == "yfinance"
    assert results["AAPL"].as_of == "2026-07-08"


def test_yfinance_batch_source_multi_ticker():
    downloader = fake_downloader_factory({"AAPL": 200.5, "MSFT": 410.0}, n_tickers=2)
    source = YfinanceBatchSource(downloader=downloader, as_of=date(2026, 7, 8))
    results = source.fetch_batch(["AAPL", "MSFT"])
    assert results["AAPL"].close == 200.5
    assert results["MSFT"].close == 410.0


def test_yfinance_batch_source_missing_ticker_returns_none():
    downloader = fake_downloader_factory({"AAPL": 200.5, "BADTICK": None}, n_tickers=2)
    source = YfinanceBatchSource(downloader=downloader, as_of=date(2026, 7, 8))
    results = source.fetch_batch(["AAPL", "BADTICK"])
    assert results["AAPL"] is not None
    assert results["BADTICK"] is None


def test_yfinance_batch_source_empty_ticker_list_returns_empty_dict():
    downloader = fake_downloader_factory({}, n_tickers=1)
    source = YfinanceBatchSource(downloader=downloader, as_of=date(2026, 7, 8))
    assert source.fetch_batch([]) == {}


# --- fetch_prices orchestration: yfinance primary, Stooq per-name fallback ----


class FakeBatchSource:
    def __init__(self, rows_by_yf_ticker: dict[str, PriceRow | None]):
        self._rows = rows_by_yf_ticker

    def fetch_batch(self, yfinance_tickers):
        return {t: self._rows.get(t) for t in yfinance_tickers}


class FakeFallbackSource:
    def __init__(self, rows_by_sec_ticker: dict[str, PriceRow | None], errors: dict[str, FetchError] | None = None):
        self._rows = rows_by_sec_ticker
        self._errors = errors or {}

    def fetch_one(self, sec_ticker):
        if sec_ticker in self._errors:
            raise self._errors[sec_ticker]
        return self._rows.get(sec_ticker)


def test_fetch_prices_all_from_yfinance():
    batch = FakeBatchSource({"AAPL": PriceRow("AAPL", "AAPL", 200.0, "2026-07-08", "yfinance")})
    fallback = FakeFallbackSource({})
    outcomes, notes = fetch_prices(["AAPL"], batch, fallback)
    assert outcomes[0].ok is True
    assert outcomes[0].price.source == "yfinance"
    assert notes == []


def test_fetch_prices_falls_back_to_stooq_when_yfinance_missing():
    batch = FakeBatchSource({"BADTICK": None})
    fallback = FakeFallbackSource({"BADTICK": PriceRow("BADTICK", "badtick.us", 5.0, "2026-07-08", "stooq")})
    outcomes, notes = fetch_prices(["BADTICK"], batch, fallback)
    assert outcomes[0].ok is True
    assert outcomes[0].price.source == "stooq"
    assert any("BADTICK" in n for n in notes)


def test_fetch_prices_both_sources_fail_produces_failed_outcome_not_dropped():
    batch = FakeBatchSource({"NODATA": None})
    fallback = FakeFallbackSource({"NODATA": None})
    outcomes, notes = fetch_prices(["NODATA"], batch, fallback)
    assert len(outcomes) == 1  # never silently dropped
    assert outcomes[0].ok is False
    assert "NODATA" in outcomes[0].error


def test_fetch_prices_stooq_fetch_error_produces_failed_outcome():
    batch = FakeBatchSource({"ERRTICK": None})
    fallback = FakeFallbackSource({}, errors={"ERRTICK": FetchError(url="x", reason="boom", ticker="ERRTICK")})
    outcomes, notes = fetch_prices(["ERRTICK"], batch, fallback)
    assert outcomes[0].ok is False


def test_fetch_prices_every_input_ticker_produces_exactly_one_outcome():
    batch = FakeBatchSource(
        {"AAPL": PriceRow("AAPL", "AAPL", 200.0, "2026-07-08", "yfinance"), "BADTICK": None}
    )
    fallback = FakeFallbackSource({"BADTICK": None})
    outcomes, notes = fetch_prices(["AAPL", "BADTICK"], batch, fallback)
    assert len(outcomes) == 2


def test_fetch_prices_uses_yfinance_ticker_mapping():
    # "BRK.B" -> yfinance ticker "BRK-B"; the fake batch source is keyed by
    # the mapped ticker, proving fetch_prices() applies the mapping before
    # calling the batch source.
    batch = FakeBatchSource({"BRK-B": PriceRow("BRK-B", "BRK-B", 450.0, "2026-07-08", "yfinance")})
    fallback = FakeFallbackSource({})
    outcomes, notes = fetch_prices(["BRK.B"], batch, fallback)
    assert outcomes[0].ok is True
    assert outcomes[0].price.sec_ticker == "BRK.B"
    assert outcomes[0].price.vendor_symbol == "BRK-B"
