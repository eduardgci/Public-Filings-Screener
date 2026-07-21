"""EDGAR submissions endpoint: per-issuer SIC code + recent form history.

Scope (methodology.md WP-2, extended WP-2b): fetch SIC (for financials/REIT/
BDC/SPAC exclusion by SIC range), recent form types + filing dates (for the
20-F/40-F ADR/FPI exclusion, D9, AND the WP-2b filer-history operating-
company check — see exclusions.py's `filer_type` stage), from
https://data.sec.gov/submissions/CIK{10digit}.json.

WP-2b (D11 revision) change: the ADR/FPI 20-F/40-F path is now the SOLE
mechanism for that exclusion (FMP's isAdr flag is gone — see
LIMITATIONS.md for the resulting precision change). This module's shape was
already ready for that; only exclusions.py's stage 5 logic changed.

Reuses WP-1's EdgarCache / RateLimiter / FetchError machinery (same pattern
as exchange_client.py/frames_client.py) rather than forking new fetch/cache/
retry code — this is an EDGAR endpoint, so it also respects the same
<=8 req/s ceiling and declared User-Agent requirement as WP-1's
companyfacts client.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

from src.fundamentals.cache import EdgarCache, today_utc
from src.fundamentals.cik import zero_pad_cik
from src.fundamentals.errors import ConfigError, FetchError
from src.fundamentals.rate_limiter import RateLimiter

SUBMISSIONS_URL_TEMPLATE = "https://data.sec.gov/submissions/CIK{cik10}.json"

DEFAULT_MAX_REQ_PER_SECOND = 8.0
DEFAULT_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_MULTIPLIER = 2.0

# Form types whose presence in recent filing history signals a foreign
# private issuer (FPI) under D9's "20-F/40-F in recent EDGAR form history"
# clause. 20-F = annual report for most FPIs; 40-F = Canadian MJDS issuers.
FPI_FORM_TYPES = frozenset({"20-F", "40-F"})

# Form types that signal an operating company actively filing periodic
# reports, for the WP-2b filer-history ETF/fund exclusion (exclusions.py).
# Funds/trusts file N-CSR/N-Q/N-PORT instead of 10-K/10-Q, so absence of
# these two form types in the lookback window is the signal, not their
# presence — see exclusions.py's filer_type stage docstring for the policy.
OPERATING_COMPANY_FORM_TYPES = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A"})


@dataclass
class IssuerSubmissionInfo:
    """Normalized view of the fields exclusions.py needs from `submissions`.

    Isolated the same way CompanyProfile isolated (removed WP-2b) FMP
    fields: raw EDGAR JSON is translated here once so downstream exclusion
    logic never touches raw dict keys directly.
    """

    cik: str
    sic: str | None  # None = unknown/unfiled SIC; surfaced, never silently dropped
    sic_description: str | None
    recent_form_types: list[str]
    recent_filing_dates: list[str]  # parallel array to recent_form_types, per SEC's schema
    raw: dict

    @property
    def files_20f_or_40f(self) -> bool:
        return any(f in FPI_FORM_TYPES for f in self.recent_form_types)

    def has_operating_company_filing_since(self, cutoff: date) -> bool | None:
        """True if a 10-K/10-K-A/10-Q/10-Q-A appears in recent filing
        history with a filingDate on or after `cutoff`. False if recent
        history exists but none qualifies. None if there is no usable
        filing-date history to evaluate at all (e.g. `recent_filing_dates`
        empty/malformed) — distinct from False so callers can surface
        "couldn't evaluate" separately from "evaluated, fails the check",
        per the project's "never silently drop on missing data" convention.

        SEC's `filings.recent` only covers the most recent ~1000 filings
        (or one year, whichever is larger) per the documented submissions
        schema — sufficient for an 18-month lookback in the vast majority
        of cases; a filer with unusually high filing volume could in theory
        have `recent` not reach back 18 months, which would make this
        return False (no qualifying form in the array) rather than None,
        since the array is present but simply doesn't contain a match. This
        edge case is noted in LIMITATIONS.md rather than specially detected,
        since detecting it reliably would require the (paginated) full
        filing history, out of WP-2b scope.
        """
        if not self.recent_form_types or not self.recent_filing_dates:
            return None
        if len(self.recent_form_types) != len(self.recent_filing_dates):
            return None  # malformed parallel arrays: can't evaluate, don't guess
        for form, filed in zip(self.recent_form_types, self.recent_filing_dates):
            if form not in OPERATING_COMPANY_FORM_TYPES:
                continue
            try:
                filed_date = datetime.strptime(filed, "%Y-%m-%d").date()
            except (TypeError, ValueError):
                continue
            if filed_date >= cutoff:
                return True
        return False


@dataclass
class SubmissionOutcome:
    cik: str
    ticker: str | None
    ok: bool
    info: IssuerSubmissionInfo | None = None
    error: FetchError | None = None
    from_cache: bool = False


def parse_submission(cik10: str, raw: dict) -> IssuerSubmissionInfo:
    """Translate raw `submissions/CIK{10d}.json` into IssuerSubmissionInfo.

    SEC's `recent.form` is a parallel array (same index = same filing) per
    the documented submissions schema; missing/empty is treated as "no
    recent forms observed", not an error — a genuinely new registrant can
    have a thin filing history without that being a data-quality problem.
    """
    sic = raw.get("sic")
    # SEC returns "" (empty string) for unfiled SIC on some shell/new
    # registrants, not just an absent key — normalize both to None so
    # downstream code has one "unknown" sentinel, per D9's "surfaced, never
    # silently kept or dropped" requirement for missing SIC.
    sic = sic if sic else None

    recent = raw.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    if not isinstance(forms, list):
        forms = []
    filing_dates = recent.get("filingDate", [])
    if not isinstance(filing_dates, list):
        filing_dates = []

    return IssuerSubmissionInfo(
        cik=cik10,
        sic=sic,
        sic_description=raw.get("sicDescription") or None,
        recent_form_types=list(forms),
        recent_filing_dates=list(filing_dates),
        raw=raw,
    )


class SicLookupClient:
    def __init__(
        self,
        user_agent: str | None,
        cache_dir: Path | str = "data/raw/submissions",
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
                "be set in .env — see .env.example. Same requirement as "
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

    def fetch_submission_info(
        self, cik: int | str, ticker: str | None = None, fetch_date: date | None = None
    ) -> IssuerSubmissionInfo:
        fetch_date = fetch_date or today_utc()
        cik10 = zero_pad_cik(cik)
        cached = self.cache.get("submissions", cik10, fetch_date)
        if cached.hit:
            return parse_submission(cik10, cached.data)
        url = SUBMISSIONS_URL_TEMPLATE.format(cik10=cik10)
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
        self.cache.put("submissions", cik10, fetch_date, data)
        return parse_submission(cik10, data)

    def fetch_submission_info_batch(
        self, ciks_by_ticker: dict[str, int | str], fetch_date: date | None = None
    ) -> list[SubmissionOutcome]:
        fetch_date = fetch_date or today_utc()
        outcomes: list[SubmissionOutcome] = []
        for ticker, cik in ciks_by_ticker.items():
            cik10 = zero_pad_cik(cik)
            was_cached = self.cache.has_fresh("submissions", cik10, fetch_date)
            try:
                info = self.fetch_submission_info(cik, ticker=ticker, fetch_date=fetch_date)
                outcomes.append(
                    SubmissionOutcome(
                        cik=cik10, ticker=ticker, ok=True, info=info, from_cache=was_cached
                    )
                )
            except FetchError as exc:
                outcomes.append(SubmissionOutcome(cik=cik10, ticker=ticker, ok=False, error=exc))
        return outcomes
