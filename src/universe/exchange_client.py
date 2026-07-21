"""SEC's own exchange-tagged ticker list: company_tickers_exchange.json.

Scope (methodology.md WP-2b / D11 revision): this REPLACES FMP's stock-list +
profile exchange field as the base universe list AND the exchange-filter
source. No vendor key, no rate-limited per-symbol profile fetch — SEC serves
the whole exchange-tagged list in one file.

Endpoint:
  https://www.sec.gov/files/company_tickers_exchange.json

Response shape (SEC's documented "fields"/"data" columnar convention, same
family as company_tickers.json but exchange-tagged):
  {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
      [320193, "Apple Inc.", "AAPL", "Nasdaq"],
      ...
    ]
  }

Reuses WP-1's EdgarClient machinery (cache/rate-limiter/retry via the shared
`_get_with_retry` pattern) rather than forking new fetch code — mirrors how
sic_lookup.py and (formerly) fmp_client.py were built on the same primitives.
This module owns its own thin HTTP client rather than extending EdgarClient
directly, so EdgarClient (WP-1, already tested/committed) stays untouched.

Field parsing is isolated in `parse_company_tickers_exchange()` so a schema
drift in SEC's file is a one-function fix, matching the isolation pattern
used for FMP's (now removed) `parse_profile()` and EDGAR's `parse_submission()`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import requests

from src.fundamentals.cache import EdgarCache, today_utc
from src.fundamentals.cik import zero_pad_cik
from src.fundamentals.errors import ConfigError, FetchError
from src.fundamentals.rate_limiter import RateLimiter

COMPANY_TICKERS_EXCHANGE_URL = "https://www.sec.gov/files/company_tickers_exchange.json"

DEFAULT_MAX_REQ_PER_SECOND = 8.0  # same WP-1 fair-access ceiling
DEFAULT_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_MULTIPLIER = 2.0

# SEC's exchange field is free text (e.g. "Nasdaq", "NYSE", "NYSE American",
# "CBOE", "" for unlisted/OTC). Normalization (mapping variant casing into
# the exclusions engine's VALID_EXCHANGES set) happens in exclusions.py, not
# here — this module only parses SEC's raw strings verbatim.


@dataclass
class ExchangeListing:
    """One row of company_tickers_exchange.json, field names normalized to
    snake_case. This is the ONLY shape downstream code (build.py,
    exclusions.py) should depend on for exchange/base-universe data."""

    cik: str  # zero-padded 10-digit, WP-1 convention
    name: str | None
    ticker: str
    exchange: str | None  # SEC's raw string; "" normalized to None


def parse_company_tickers_exchange(raw: dict) -> list[ExchangeListing]:
    """Parse the fields/data columnar payload into ExchangeListing rows.

    Tolerant of within-file row noise (missing ticker/cik), same convention
    as cik_base_list.parse_company_tickers(): a single malformed row in a
    10,000+ row SEC file should not abort the whole fetch. Raises FetchError
    (not silently returns []) if the top-level shape itself is wrong (no
    "fields"/"data" keys) — that is a schema-drift signal, not row noise.
    """
    fields = raw.get("fields")
    data = raw.get("data")
    if not isinstance(fields, list) or not isinstance(data, list):
        raise FetchError(
            url=COMPANY_TICKERS_EXCHANGE_URL,
            reason=f"unexpected response shape: missing/invalid 'fields' or 'data' keys "
            f"(got fields={type(fields)}, data={type(data)})",
        )
    try:
        cik_idx = fields.index("cik")
        name_idx = fields.index("name")
        ticker_idx = fields.index("ticker")
        exchange_idx = fields.index("exchange")
    except ValueError as exc:
        raise FetchError(
            url=COMPANY_TICKERS_EXCHANGE_URL,
            reason=f"expected fields ['cik','name','ticker','exchange'], got {fields!r}: {exc}",
        ) from exc

    out: list[ExchangeListing] = []
    for row in data:
        if not isinstance(row, list) or len(row) <= max(cik_idx, name_idx, ticker_idx, exchange_idx):
            continue  # malformed row, skip (row noise, not fatal)
        cik_raw = row[cik_idx]
        ticker = row[ticker_idx]
        if cik_raw is None or not ticker:
            continue
        try:
            cik10 = zero_pad_cik(cik_raw)
        except ValueError:
            continue
        exchange_raw = row[exchange_idx]
        exchange = exchange_raw if exchange_raw else None
        out.append(
            ExchangeListing(
                cik=cik10,
                name=row[name_idx] or None,
                ticker=ticker,
                exchange=exchange,
            )
        )
    return out


class ExchangeClient:
    """Fetch/cache company_tickers_exchange.json. Fetch+cache only — no
    exchange filtering policy here (that's exclusions.py, config-driven)."""

    def __init__(
        self,
        user_agent: str | None,
        cache_dir: Path | str = "data/raw/company_tickers_exchange",
        max_req_per_second: float = DEFAULT_MAX_REQ_PER_SECOND,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_multiplier: float = DEFAULT_BACKOFF_MULTIPLIER,
        session: requests.Session | None = None,
        sleep_func=time.sleep,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise ConfigError(
                "EDGAR_USER_AGENT is required (format: 'Name email') and must "
                "be set in .env — see .env.example. This endpoint is served by "
                "sec.gov, so it carries the same fair-access requirement as "
                "src.fundamentals.edgar_client.EdgarClient."
            )
        self.user_agent = user_agent.strip()
        self.cache = EdgarCache(cache_dir)
        self.max_attempts = max_attempts
        self.backoff_base_seconds = backoff_base_seconds
        self.backoff_multiplier = backoff_multiplier
        self.session = session or requests.Session()
        self.sleep_func = sleep_func
        self.rate_limiter = rate_limiter or RateLimiter(max_req_per_second)

    def _headers(self) -> dict:
        return {"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}

    def _get_with_retry(self, url: str) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            self.rate_limiter.wait()
            try:
                resp = self.session.get(url, headers=self._headers(), timeout=30)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt == self.max_attempts:
                    raise FetchError(
                        url=url, reason=f"network error: {exc}", attempts=attempt
                    ) from exc
                self._sleep_backoff(attempt)
                continue

            if resp.status_code == 200:
                return resp

            if resp.status_code in DEFAULT_RETRY_STATUSES and attempt < self.max_attempts:
                self._sleep_backoff(attempt)
                continue

            raise FetchError(
                url=url,
                reason=f"HTTP {resp.status_code}",
                status_code=resp.status_code,
                attempts=attempt,
            )

        raise FetchError(url=url, reason=f"exhausted retries: {last_exc}", attempts=self.max_attempts)

    def _sleep_backoff(self, attempt: int) -> None:
        delay = self.backoff_base_seconds * (self.backoff_multiplier ** (attempt - 1))
        self.sleep_func(delay)

    def fetch_company_tickers_exchange(self, fetch_date: date | None = None) -> dict:
        """Fetch (or reuse same-day cache of) the raw fields/data payload."""
        fetch_date = fetch_date or today_utc()
        cached = self.cache.get("company_tickers_exchange", "company_tickers_exchange", fetch_date)
        if cached.hit:
            return cached.data
        resp = self._get_with_retry(COMPANY_TICKERS_EXCHANGE_URL)
        try:
            data = resp.json()
        except ValueError as exc:
            raise FetchError(
                url=COMPANY_TICKERS_EXCHANGE_URL, reason=f"malformed JSON: {exc}"
            ) from exc
        self.cache.put("company_tickers_exchange", "company_tickers_exchange", fetch_date, data)
        return data

    def fetch_listings(self, fetch_date: date | None = None) -> list[ExchangeListing]:
        """Fetch (or reuse cache) and parse into ExchangeListing rows."""
        raw = self.fetch_company_tickers_exchange(fetch_date=fetch_date)
        return parse_company_tickers_exchange(raw)
