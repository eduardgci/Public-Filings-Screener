"""Ticker-symbol mapping rules between SEC/EDGAR ticker conventions and each
free price source's own symbol convention (methodology.md WP-2b item 3).

SEC's company_tickers_exchange.json uses a dot for share-class suffixes
(e.g. "BRK.B" for Berkshire Hathaway class B). Neither free price source
uses a dot:

  - yfinance / Yahoo Finance convention: hyphen, uppercase   -> "BRK-B"
  - Stooq convention: hyphen, lowercase, ".us" market suffix -> "brk-b.us"

These are the only two transformations documented/applied here. Both are
pure string transforms — no network calls, no vendor-specific lookup table,
so they need no fixture/cache and are trivially unit-testable.

Scope note: this handles the SEC-dot -> vendor-hyphen convention for class
shares. It does NOT attempt to resolve tickers that differ for other
reasons (mergers, renames, vendor-specific delisted-symbol suffixes like
Yahoo's date-stamped variants) — those are out of scope for WP-2b and, if
encountered, surface as a per-name price-fetch failure (never silently
substituted), consistent with the "fail loud per name" convention used
throughout this pipeline.
"""

from __future__ import annotations


def to_yfinance_ticker(sec_ticker: str) -> str:
    """SEC ticker -> Yahoo/yfinance ticker: dot -> hyphen, uppercase.

    "BRK.B" -> "BRK-B"; "AAPL" -> "AAPL" (no-op for tickers without a class
    suffix, which is the overwhelming majority of the universe).
    """
    return sec_ticker.strip().upper().replace(".", "-")


def to_stooq_symbol(sec_ticker: str) -> str:
    """SEC ticker -> Stooq symbol: dot -> hyphen, lowercase, '.us' suffix.

    "BRK.B" -> "brk-b.us"; "AAPL" -> "aapl.us". The '.us' market suffix is
    Stooq's convention for US-listed equities (Stooq is multi-market; other
    suffixes exist for other exchanges but are out of scope here since this
    universe is NYSE/Nasdaq-only per D9).
    """
    return sec_ticker.strip().lower().replace(".", "-") + ".us"
