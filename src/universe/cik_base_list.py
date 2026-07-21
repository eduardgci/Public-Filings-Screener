"""Ticker -> CIK base list from SEC's company_tickers.json.

Scope (WP-2 spec item 1): reuse WP-1's EdgarClient.fetch_company_tickers()
machinery (cache + rate-limit already built there) and parse its response
into a flat list of (ticker, cik) pairs. No new fetch/cache code here —
this module is a thin parser over what WP-1 already fetches.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.fundamentals.cik import zero_pad_cik


@dataclass
class TickerCik:
    ticker: str
    cik: str  # zero-padded 10-digit, per WP-1 convention
    name: str | None


def parse_company_tickers(raw: dict) -> list[TickerCik]:
    """Parse the raw company_tickers.json payload into TickerCik rows.

    SEC's file is a dict keyed by arbitrary string indices ("0", "1", ...),
    each value {"cik_str": int, "ticker": str, "title": str}. Malformed
    entries (missing ticker/cik_str) are skipped, not fatal — a single bad
    entry in a 10,000+ row SEC file should not abort the whole fetch; WP-1's
    fetch layer already fails loudly on transport/parse errors for the file
    as a whole, so this is about tolerating within-file row noise only.
    """
    out: list[TickerCik] = []
    for entry in raw.values():
        ticker = entry.get("ticker")
        cik_str = entry.get("cik_str")
        if not ticker or cik_str is None:
            continue
        try:
            cik10 = zero_pad_cik(cik_str)
        except ValueError:
            continue
        out.append(TickerCik(ticker=ticker, cik=cik10, name=entry.get("title")))
    return out
