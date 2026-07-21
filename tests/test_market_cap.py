"""Tests for src.market.market_cap (WP-2b item 4): shares x price, missing-
data handling, D1 inclusive band check convenience function."""

from __future__ import annotations

from src.market.market_cap import band_check, compute_market_cap


def test_compute_market_cap_multiplies_shares_and_price():
    result = compute_market_cap(
        cik="0000000001",
        ticker="TEST",
        shares=10_000_000.0,
        shares_frame_used="CY2026Q2I",
        price=25.0,
        price_as_of="2026-07-08",
        price_source="yfinance",
    )
    assert result.market_cap == 250_000_000.0
    assert result.shares_frame_used == "CY2026Q2I"
    assert result.price_source == "yfinance"


def test_compute_market_cap_missing_shares_returns_none_not_zero():
    result = compute_market_cap(
        cik="0000000001",
        ticker="TEST",
        shares=None,
        shares_frame_used=None,
        price=25.0,
        price_as_of="2026-07-08",
        price_source="yfinance",
    )
    assert result.market_cap is None


def test_compute_market_cap_missing_price_returns_none_not_zero():
    result = compute_market_cap(
        cik="0000000001",
        ticker="TEST",
        shares=10_000_000.0,
        shares_frame_used="CY2026Q2I",
        price=None,
        price_as_of=None,
        price_source=None,
    )
    assert result.market_cap is None


def test_compute_market_cap_carries_multi_class_flag():
    result = compute_market_cap(
        cik="0000000001",
        ticker="TEST",
        shares=10_000_000.0,
        shares_frame_used="CY2026Q2I",
        price=25.0,
        price_as_of="2026-07-08",
        price_source="yfinance",
        is_multi_class_shares=True,
    )
    assert result.is_multi_class_shares is True


# --- band_check -----------------------------------------------------------------


def test_band_check_inside_band():
    assert band_check(250_000_000.0, floor_usd=100_000_000.0, ceiling_usd=500_000_000.0) is True


def test_band_check_exactly_floor_included():
    assert band_check(100_000_000.0, floor_usd=100_000_000.0, ceiling_usd=500_000_000.0) is True


def test_band_check_exactly_ceiling_included():
    assert band_check(500_000_000.0, floor_usd=100_000_000.0, ceiling_usd=500_000_000.0) is True


def test_band_check_below_floor_excluded():
    assert band_check(99_999_999.99, floor_usd=100_000_000.0, ceiling_usd=500_000_000.0) is False


def test_band_check_above_ceiling_excluded():
    assert band_check(500_000_000.01, floor_usd=100_000_000.0, ceiling_usd=500_000_000.0) is False


def test_band_check_none_market_cap_returns_none_not_false():
    assert band_check(None, floor_usd=100_000_000.0, ceiling_usd=500_000_000.0) is None
