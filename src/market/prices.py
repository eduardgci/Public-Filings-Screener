"""Price fetch: yfinance batch download primary, Stooq CSV per-name fallback
(BUILD_PLAN.md WP-2b item 3, replacing FMP's price/market-cap field).

Fetch ONLY for names that already survived the exchange/SIC/filer-type
filters (spec item 3's "never price the full ~7,000-name list") — callers
are responsible for passing in the already-filtered ticker set; this module
does not know about or enforce the universe size itself.

Design:
  - `YfinanceBatchSource` wraps `yfinance.download()` for a whole ticker
    batch in one call (yfinance's own batching, not a loop of single-ticker
    calls) — the primary path.
  - `StooqSource` fetches one CSV per ticker (`https://stooq.com/q/l/?...`)
    — used only as a per-name fallback for tickers yfinance didn't return
    usable data for, per spec item 3.
  - Both sources are injected as objects (not hardcoded to the `yfinance`
    module or `requests.get`) so tests can substitute fakes — this sandbox
    cannot reach either endpoint (see BUILD_PLAN kickoff, "ENVIRONMENT
    FACT"), so `fetch_prices()` itself is never exercised against a live
    network call in the test suite.
  - Every returned PriceRow carries `source` ("yfinance" or "stooq") and
    `as_of` (the date of the price observation) so provenance is visible
    downstream (market cap calc, output CSV) per spec item 3/4's "every
    price row carries source + as-of date."
"""

from __future__ import annotations

import csv
import io
import json
import time
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Protocol

import requests

from src.fundamentals.errors import FetchError
from src.market.ticker_mapping import to_stooq_symbol, to_yfinance_ticker

# `h` includes the header row so csv.DictReader sees column names (matches
# the fixture shape); without it Stooq returns headerless data. Stooq also
# rejects Python's default User-Agent, so StooqSource sends a browser-like
# one (observed live 2026-07-08: default UA -> HTTP 404 on every symbol).
STOOQ_URL_TEMPLATE = "https://stooq.com/q/l/?s={symbol}&f=sd2t2ohlcv&h&e=csv"
STOOQ_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) small-cap-screen research"
}


@dataclass
class PriceRow:
    """One ticker's close price + provenance. `sec_ticker` is the SEC/EDGAR
    ticker (the join key back to universe.csv); `vendor_symbol` is whatever
    symbol the source actually used (post ticker-mapping) — kept so a price
    discrepancy is traceable to the exact symbol queried."""

    sec_ticker: str
    vendor_symbol: str
    close: float
    as_of: str  # ISO date of the price observation
    source: str  # "yfinance" | "stooq"


@dataclass
class PriceOutcome:
    sec_ticker: str
    ok: bool
    price: PriceRow | None = None
    error: str | None = None


class BatchPriceSource(Protocol):
    def fetch_batch(self, yfinance_tickers: list[str]) -> dict[str, PriceRow | None]:
        """Return {yfinance_ticker: PriceRow or None (no usable data)}."""
        ...


class PerNamePriceSource(Protocol):
    def fetch_one(self, sec_ticker: str) -> PriceRow | None:
        """Return a PriceRow for one SEC ticker, or None if unavailable."""
        ...


class YfinanceBatchSource:
    """Wraps yfinance's batch `download()` call. Injectable `downloader`
    (defaults to the real `yfinance.download`) so tests never need a real
    yfinance install to hit the network — they can substitute a fake that
    returns a canned DataFrame-shaped object."""

    def __init__(
        self,
        downloader=None,
        as_of: date | None = None,
        chunk_size: int = 200,
        pause_seconds: float = 2.0,
        max_chunk_retries: int = 2,
        backoff_seconds: float = 45.0,
        sleeper=time.sleep,
    ) -> None:
        if downloader is None:
            import yfinance as yf

            downloader = yf.download
        self._downloader = downloader
        self._as_of = as_of
        self.chunk_size = max(1, chunk_size)
        self.pause_seconds = pause_seconds
        self.max_chunk_retries = max_chunk_retries
        self.backoff_seconds = backoff_seconds
        self._sleep = sleeper
        # Names whose chunk looked rate-limited even after retries. Callers
        # (fetch_prices) must NOT send these to the per-name fallback — they
        # are retryable on a later run, not "no data exists".
        self.rate_limited: set[str] = set()

    def _download_chunk(self, chunk: list[str]) -> dict[str, "PriceRow | None"]:
        # threads=False: sequential per-ticker requests inside yfinance —
        # slower but paced; threads=True was what triggered Yahoo's rate
        # limiter on the full-universe run (observed 2026-07-08).
        data = self._downloader(
            tickers=chunk,
            period="1d",
            group_by="ticker",
            progress=False,
            threads=False,
        )
        as_of = (self._as_of or date.today()).isoformat()
        results: dict[str, PriceRow | None] = {}
        for ticker in chunk:
            close = _extract_yfinance_close(data, ticker, len(chunk))
            if close is None:
                results[ticker] = None
            else:
                results[ticker] = PriceRow(
                    sec_ticker=ticker,  # overwritten by caller with the real SEC ticker
                    vendor_symbol=ticker,
                    close=close,
                    as_of=as_of,
                    source="yfinance",
                )
        return results

    def fetch_batch(self, yfinance_tickers: list[str]) -> dict[str, "PriceRow | None"]:
        """Chunked, paced batch fetch with rate-limit backoff.

        A chunk where >=90% of names came back empty (and the chunk is big
        enough for that to be signal, not noise) is treated as suspected
        rate-limiting: back off and retry up to max_chunk_retries, then
        record the still-empty names in self.rate_limited instead of
        pretending Yahoo said "no such ticker".
        """
        self.rate_limited = set()
        if not yfinance_tickers:
            return {}
        results: dict[str, PriceRow | None] = {}
        chunks = [
            yfinance_tickers[i : i + self.chunk_size]
            for i in range(0, len(yfinance_tickers), self.chunk_size)
        ]
        for idx, chunk in enumerate(chunks):
            if idx > 0 and self.pause_seconds > 0:
                self._sleep(self.pause_seconds)
            chunk_results = self._download_chunk(chunk)
            failures = sum(1 for v in chunk_results.values() if v is None)
            retries = 0
            while (
                len(chunk) >= 20
                and failures / len(chunk) >= 0.9
                and retries < self.max_chunk_retries
            ):
                retries += 1
                print(
                    f"  [prices] chunk {idx + 1}/{len(chunks)}: {failures}/{len(chunk)} empty — "
                    f"suspected rate limit, backing off {self.backoff_seconds:.0f}s "
                    f"(retry {retries}/{self.max_chunk_retries})",
                    flush=True,
                )
                self._sleep(self.backoff_seconds * retries)
                chunk_results = self._download_chunk(chunk)
                failures = sum(1 for v in chunk_results.values() if v is None)
            if len(chunk) >= 20 and failures / len(chunk) >= 0.9:
                # Still looks throttled after retries: mark the misses as
                # rate-limited (retryable) rather than definitively no-data.
                self.rate_limited.update(t for t, v in chunk_results.items() if v is None)
            results.update(chunk_results)
            print(
                f"  [prices] chunk {idx + 1}/{len(chunks)}: "
                f"{len(chunk) - failures}/{len(chunk)} priced",
                flush=True,
            )
        return results


def _extract_yfinance_close(data, ticker: str, n_tickers: int) -> float | None:
    """Pull the most recent 'Close' value for one ticker out of whatever
    shape yfinance.download() returned. Isolated so schema quirks (single-
    vs-multi-ticker column shape, empty frame, all-NaN column) are handled
    in one place, not scattered through the batch loop."""
    try:
        if data is None or len(data) == 0:
            return None
        if n_tickers == 1:
            col = data["Close"] if "Close" in data.columns else None
        else:
            # MultiIndex columns: (ticker, field)
            if ticker not in data.columns.get_level_values(0):
                return None
            col = data[ticker]["Close"]
        if col is None or len(col) == 0:
            return None
        last_valid = col.dropna()
        if len(last_valid) == 0:
            return None
        return float(last_valid.iloc[-1])
    except Exception:
        # Any unexpected shape/parsing issue degrades to "no data for this
        # ticker" rather than crashing the whole batch — the per-name Stooq
        # fallback picks it up.
        return None


class StooqSource:
    """Per-name Stooq CSV fetch: https://stooq.com/q/l/?s={symbol}.us&f=sd2t2ohlcv&e=csv

    CSV columns per the `f=sd2t2ohlcv` field spec: Symbol, Date, Time, Open,
    High, Low, Close, Volume. A delisted/unknown symbol returns a row of
    "N/D" (no data) placeholders rather than an HTTP error — handled here
    so callers get a clean None instead of a garbage float.
    """

    def __init__(self, session: requests.Session | None = None, timeout: int = 15) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout

    def fetch_one(self, sec_ticker: str) -> PriceRow | None:
        symbol = to_stooq_symbol(sec_ticker)
        url = STOOQ_URL_TEMPLATE.format(symbol=symbol)
        try:
            resp = self.session.get(url, timeout=self.timeout, headers=STOOQ_HEADERS)
        except requests.RequestException as exc:
            raise FetchError(url=url, reason=f"network error: {exc}", ticker=sec_ticker) from exc
        if resp.status_code != 200:
            raise FetchError(
                url=url, reason=f"Stooq HTTP {resp.status_code}", status_code=resp.status_code, ticker=sec_ticker
            )
        return parse_stooq_csv(sec_ticker, symbol, resp.text)


def parse_stooq_csv(sec_ticker: str, vendor_symbol: str, csv_text: str) -> PriceRow | None:
    """Parse one Stooq `f=sd2t2ohlcv` CSV response. Returns None (not an
    exception) for the "N/D" no-data case — that's an expected outcome for
    delisted/unknown symbols, not a fetch failure."""
    reader = csv.DictReader(io.StringIO(csv_text))
    try:
        row = next(reader)
    except StopIteration:
        return None
    close_raw = row.get("Close")
    date_raw = row.get("Date")
    if not close_raw or close_raw.strip().upper() == "N/D":
        return None
    try:
        close = float(close_raw)
    except ValueError:
        return None
    return PriceRow(
        sec_ticker=sec_ticker,
        vendor_symbol=vendor_symbol,
        close=close,
        as_of=date_raw or "",
        source="stooq",
    )


def _load_price_cache(cache_path: Path | None) -> dict[str, PriceRow]:
    if cache_path is None or not cache_path.exists():
        return {}
    try:
        raw = json.loads(cache_path.read_text())
        return {t: PriceRow(**d) for t, d in raw.items()}
    except Exception:
        # Corrupt cache is surfaced by refetching, never by crashing.
        return {}


def _save_price_cache(cache_path: Path | None, cache: dict[str, PriceRow]) -> None:
    if cache_path is None:
        return
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps({t: asdict(r) for t, r in cache.items()}, indent=1))


def fetch_prices(
    sec_tickers: list[str],
    batch_source: BatchPriceSource,
    fallback_source: PerNamePriceSource,
    cache_path: Path | None = None,
    fallback_pause_seconds: float = 0.3,
    sleeper=time.sleep,
) -> tuple[list[PriceOutcome], list[str]]:
    """Fetch prices for `sec_tickers`: same-day cache first, then yfinance
    batch, then Stooq per-name fallback for names yfinance *definitively*
    had no data for.

    Rate-limited names (batch_source.rate_limited, when the source exposes
    it) are NOT sent to Stooq — throttling is retryable, and flooding the
    fallback with thousands of names just gets the fallback throttled too
    (observed 2026-07-08). They come back ok=False with a "rate limited"
    error; a re-run resumes from the cache and retries only them.

    Every input ticker produces exactly one PriceOutcome — the
    "never silently skip a name" guarantee. Returns (outcomes, notes).
    """
    notes: list[str] = []
    cache = _load_price_cache(cache_path)
    outcomes: list[PriceOutcome] = []

    to_fetch: list[str] = []
    for t in sec_tickers:
        row = cache.get(t)
        if row is not None:
            outcomes.append(PriceOutcome(sec_ticker=t, ok=True, price=row))
        else:
            to_fetch.append(t)
    if cache and to_fetch:
        notes.append(
            f"{len(sec_tickers) - len(to_fetch)} price(s) served from cache "
            f"({cache_path}); fetching {len(to_fetch)}"
        )

    yf_ticker_by_sec = {t: to_yfinance_ticker(t) for t in to_fetch}
    batch_results = batch_source.fetch_batch(list(yf_ticker_by_sec.values()))
    rate_limited_yf: set[str] = getattr(batch_source, "rate_limited", set())

    for sec_ticker in to_fetch:
        yf_ticker = yf_ticker_by_sec[sec_ticker]
        row = batch_results.get(yf_ticker)
        if row is not None:
            row.sec_ticker = sec_ticker
            row.vendor_symbol = yf_ticker
            cache[sec_ticker] = row
            outcomes.append(PriceOutcome(sec_ticker=sec_ticker, ok=True, price=row))
            continue

        if yf_ticker in rate_limited_yf:
            outcomes.append(
                PriceOutcome(
                    sec_ticker=sec_ticker,
                    ok=False,
                    error="yfinance rate limited (retryable) — re-run to resume from cache",
                )
            )
            continue

        # yfinance definitively had no usable price -> Stooq fallback.
        notes.append(f"{sec_ticker}: no yfinance data, falling back to Stooq")
        if fallback_pause_seconds > 0:
            sleeper(fallback_pause_seconds)
        try:
            fallback_row = fallback_source.fetch_one(sec_ticker)
        except FetchError as exc:
            outcomes.append(
                PriceOutcome(sec_ticker=sec_ticker, ok=False, error=exc.to_message())
            )
            continue

        if fallback_row is None:
            outcomes.append(
                PriceOutcome(
                    sec_ticker=sec_ticker,
                    ok=False,
                    error=f"no price data from yfinance or Stooq for {sec_ticker}",
                )
            )
        else:
            cache[sec_ticker] = fallback_row
            outcomes.append(PriceOutcome(sec_ticker=sec_ticker, ok=True, price=fallback_row))

    _save_price_cache(cache_path, cache)
    return outcomes, notes
