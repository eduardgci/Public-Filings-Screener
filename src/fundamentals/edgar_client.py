"""SEC EDGAR client: ticker->CIK map + companyfacts fetch, cached and rate-limited.

Scope (methodology.md WP-1): fetch and cache only. No XBRL interpretation,
TTM stitching, or metric computation happens here (that's WP-3/WP-4) — this
client hands back raw parsed JSON as SEC returns it.

Endpoints:
  - https://www.sec.gov/files/company_tickers.json         (ticker -> CIK map)
  - https://data.sec.gov/api/xbrl/companyfacts/CIK{10d}.json (per-issuer facts)

Fair-access requirements enforced here: declared User-Agent on every request,
rate limit <= 8 req/s, retry with backoff on 429/5xx, on-disk same-day cache.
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

COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_FACTS_URL_TEMPLATE = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"

DEFAULT_MAX_REQ_PER_SECOND = 8.0  # stricter than SEC's fair-access ceiling of 10 req/s
DEFAULT_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_MULTIPLIER = 2.0


@dataclass
class FetchOutcome:
    """Wraps a fetch so batch callers get data-or-error without exceptions
    aborting the whole run — the concrete mechanism behind "fail loudly,
    never silently skip an issuer": every issuer gets an outcome, and a
    failed one carries a FetchError instead of being omitted from results.
    """

    key: str
    ok: bool
    data: dict | list | None = None
    error: FetchError | None = None
    from_cache: bool = False


class EdgarClient:
    def __init__(
        self,
        user_agent: str | None,
        cache_dir: Path | str = "data/raw",
        max_req_per_second: float = DEFAULT_MAX_REQ_PER_SECOND,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_multiplier: float = DEFAULT_BACKOFF_MULTIPLIER,
        session: requests.Session | None = None,
        sleep_func=time.sleep,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        if not user_agent or not user_agent.strip():
            # Fail loud at construction, not on first request: a run with no
            # User-Agent should never make it far enough to hit EDGAR at all.
            raise ConfigError(
                "EDGAR_USER_AGENT is required (format: 'Name email') and must "
                "be set in .env — see .env.example. SEC EDGAR fair-access "
                "policy requires every requester to self-identify."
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
        # Declared User-Agent on every single request — the whole point of
        # the ConfigError guard above is to make this line never see None.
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
                        url=url,
                        reason=f"network error: {exc}",
                        attempts=attempt,
                    ) from exc
                self._sleep_backoff(attempt)
                continue

            if resp.status_code == 200:
                return resp

            if resp.status_code in DEFAULT_RETRY_STATUSES and attempt < self.max_attempts:
                self._sleep_backoff(attempt)
                continue

            # Non-retryable status, or retries exhausted: fail loud with the
            # structured record rather than returning a partial/empty result.
            raise FetchError(
                url=url,
                reason=f"HTTP {resp.status_code}",
                status_code=resp.status_code,
                attempts=attempt,
            )

        # Unreachable in practice (loop always returns or raises), but keeps
        # mypy/readers honest about the function's exit paths.
        raise FetchError(url=url, reason=f"exhausted retries: {last_exc}", attempts=self.max_attempts)

    def _sleep_backoff(self, attempt: int) -> None:
        delay = self.backoff_base_seconds * (self.backoff_multiplier ** (attempt - 1))
        self.sleep_func(delay)

    def fetch_company_tickers(self, fetch_date: date | None = None) -> dict:
        """Fetch (or reuse same-day cache of) the ticker -> CIK map."""
        fetch_date = fetch_date or today_utc()
        cached = self.cache.get("company_tickers", "company_tickers", fetch_date)
        if cached.hit:
            return cached.data
        resp = self._get_with_retry(COMPANY_TICKERS_URL)
        try:
            data = resp.json()
        except ValueError as exc:
            raise FetchError(
                url=COMPANY_TICKERS_URL, reason=f"malformed JSON: {exc}"
            ) from exc
        self.cache.put("company_tickers", "company_tickers", fetch_date, data)
        return data

    def fetch_company_facts(
        self, cik: int | str, ticker: str | None = None, fetch_date: date | None = None
    ) -> dict:
        """Fetch (or reuse same-day cache of) companyfacts for one issuer.

        Raises FetchError on failure — never returns a partial/empty dict in
        place of a real failure (fail loud, no silent skip). Use
        fetch_company_facts_batch() for the "keep going, collect errors"
        behavior needed when fetching many issuers.
        """
        fetch_date = fetch_date or today_utc()
        cik10 = zero_pad_cik(cik)
        cached = self.cache.get("companyfacts", cik10, fetch_date)
        if cached.hit:
            return cached.data
        url = COMPANY_FACTS_URL_TEMPLATE.format(cik10=cik10)
        try:
            resp = self._get_with_retry(url)
        except FetchError as exc:
            exc.cik = cik10
            exc.ticker = ticker
            raise
        try:
            data = resp.json()
        except ValueError as exc:
            raise FetchError(
                url=url, reason=f"malformed JSON: {exc}", cik=cik10, ticker=ticker
            ) from exc
        self.cache.put("companyfacts", cik10, fetch_date, data)
        return data

    def fetch_company_facts_batch(
        self, ciks_by_ticker: dict[str, int | str], fetch_date: date | None = None
    ) -> list[FetchOutcome]:
        """Fetch companyfacts for many issuers, never aborting the batch on
        one failure. Every input ticker gets exactly one FetchOutcome back —
        this is the structural guarantee behind "never silently skip an
        issuer": callers can assert len(outcomes) == len(ciks_by_ticker).
        """
        fetch_date = fetch_date or today_utc()
        outcomes: list[FetchOutcome] = []
        for ticker, cik in ciks_by_ticker.items():
            cik10 = zero_pad_cik(cik)
            was_cached = self.cache.has_fresh("companyfacts", cik10, fetch_date)
            try:
                data = self.fetch_company_facts(cik, ticker=ticker, fetch_date=fetch_date)
                outcomes.append(
                    FetchOutcome(key=ticker, ok=True, data=data, from_cache=was_cached)
                )
            except FetchError as exc:
                outcomes.append(FetchOutcome(key=ticker, ok=False, error=exc))
        return outcomes
