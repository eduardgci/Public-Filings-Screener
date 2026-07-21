"""Tests for src.market.ticker_mapping (WP-2b item 3): SEC-dot -> vendor
symbol conventions for both free price sources."""

from __future__ import annotations

import pytest

from src.market.ticker_mapping import to_stooq_symbol, to_yfinance_ticker


@pytest.mark.parametrize(
    "sec_ticker,expected",
    [
        ("BRK.B", "BRK-B"),
        ("AAPL", "AAPL"),
        ("aapl", "AAPL"),
        ("BF.B", "BF-B"),
    ],
)
def test_to_yfinance_ticker(sec_ticker, expected):
    assert to_yfinance_ticker(sec_ticker) == expected


@pytest.mark.parametrize(
    "sec_ticker,expected",
    [
        ("BRK.B", "brk-b.us"),
        ("AAPL", "aapl.us"),
        ("BF.B", "bf-b.us"),
    ],
)
def test_to_stooq_symbol(sec_ticker, expected):
    assert to_stooq_symbol(sec_ticker) == expected
