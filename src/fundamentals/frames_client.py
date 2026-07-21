"""SEC XBRL frames API: one call returns a single fact for every filer in a
given period, instead of one companyfacts call per issuer.

Scope (methodology.md WP-2b / D11 revision): used here specifically for
cover-page shares outstanding —
  https://data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/shares/CY{yyyy}Q{q}I.json
— replacing FMP's per-symbol market-cap/shares field. "I" suffix = the
frame is an *instantaneous* (point-in-time) fact, not a duration; this is
the correct suffix for a balance-sheet-date-style cover-page shares count
(see SEC's XBRL frames API documentation).

This module is fetch+cache+parse only. It does NOT decide which frame is
"most recent" relative to today, does NOT decide the one-quarter-fallback
policy, and does NOT sum multi-class shares per CIK — those are src/market/
concerns (src/market/shares.py) that consume this client's output. Kept
separate the same way sic_lookup.py's raw-JSON parsing is separate from
exclusions.py's policy.

Reuses WP-1's EdgarCache/RateLimiter/FetchError primitives, same pattern as
exchange_client.py and sic_lookup.py.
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

FRAMES_URL_TEMPLATE = (
    "https://data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/"
    "shares/CY{year}Q{quarter}I.json"
)

DEFAULT_MAX_REQ_PER_SECOND = 8.0
DEFAULT_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_MULTIPLIER = 2.0


@dataclass
class FrameFact:
    """One filer's cover-page shares-outstanding fact within a frame.

    A single CIK can appear MORE THAN ONCE in a frame's `data` array for
    dual-/multi-class issuers (one fact per share class the filer tags on
    its cover page) — this dataclass is one row, one fact; per-CIK
    aggregation across classes is src/market/shares.py's job, not this
    module's (fetch+parse only, per module docstring).
    """

    cik: str  # zero-padded 10-digit
    entity_name: str | None
    value: float
    unit: str  # "shares", per the frames endpoint's own unit field
    end_date: str | None  # the cover-page "as of" instant date (YYYY-MM-DD)
    accn: str | None
    form: str | None
    fy: int | None
    fp: str | None


@dataclass
class Frame:
    """Parsed frames response: the fact list plus the frame's own metadata
    (period label, unit) so callers can stamp an as-of frame on their
    output without re-deriving it from the URL string."""

    frame_label: str  # e.g. "CY2026Q1I", as SEC's own "pts"/"frame" field reports
    unit: str
    facts: list[FrameFact]
    raw: dict


def parse_frame(raw: dict) -> Frame:
    """Translate raw frames JSON into a Frame. Isolated per the same
    "one function absorbs schema risk" pattern as parse_profile/
    parse_submission/parse_company_tickers_exchange.

    SEC's frames response shape (documented):
      {
        "taxonomy": "dei", "tag": "EntityCommonStockSharesOutstanding",
        "ccp": "CY2026Q1I", "uom": "shares", "pts": <count>,
        "data": [
          {"accn": "...", "cik": 320193, "entityName": "Apple Inc.",
           "loc": "...", "start": null, "end": "2026-01-15",
           "val": 15000000000, "fy": 2026, "fp": "Q1", "form": "10-Q",
           "filed": "2026-02-01"},
          ...
        ]
      }
    """
    data = raw.get("data")
    if not isinstance(data, list):
        raise FetchError(
            url="(frames)", reason=f"unexpected response shape: missing/invalid 'data' key (got {type(data)})"
        )
    unit = raw.get("uom") or "shares"
    frame_label = raw.get("ccp") or raw.get("frame") or ""

    facts: list[FrameFact] = []
    for entry in data:
        cik_raw = entry.get("cik")
        val = entry.get("val")
        if cik_raw is None or val is None:
            continue  # row noise: skip, not fatal (same tolerance as other SEC list parsers)
        try:
            cik10 = zero_pad_cik(cik_raw)
        except ValueError:
            continue
        facts.append(
            FrameFact(
                cik=cik10,
                entity_name=entry.get("entityName"),
                value=float(val),
                unit=unit,
                end_date=entry.get("end"),
                accn=entry.get("accn"),
                form=entry.get("form"),
                fy=entry.get("fy"),
                fp=entry.get("fp"),
            )
        )
    return Frame(frame_label=frame_label, unit=unit, facts=facts, raw=raw)


class FramesClient:
    def __init__(
        self,
        user_agent: str | None,
        cache_dir: Path | str = "data/raw/frames",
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
                "be set in .env — see .env.example. data.sec.gov carries the "
                "same fair-access requirement as the companyfacts endpoint."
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

    def fetch_shares_frame_raw(
        self, year: int, quarter: int, fetch_date: date | None = None
    ) -> dict:
        """Fetch (or reuse same-day cache of) the raw CY{year}Q{quarter}I
        shares-outstanding frame."""
        if quarter not in (1, 2, 3, 4):
            raise ValueError(f"quarter must be 1-4, got {quarter}")
        fetch_date = fetch_date or today_utc()
        cache_key = f"CY{year}Q{quarter}I"
        cached = self.cache.get("shares_outstanding_frame", cache_key, fetch_date)
        if cached.hit:
            return cached.data
        url = FRAMES_URL_TEMPLATE.format(year=year, quarter=quarter)
        resp = self._get_with_retry(url)
        try:
            data = resp.json()
        except ValueError as exc:
            raise FetchError(url=url, reason=f"malformed JSON: {exc}") from exc
        self.cache.put("shares_outstanding_frame", cache_key, fetch_date, data)
        return data

    def fetch_shares_frame(
        self, year: int, quarter: int, fetch_date: date | None = None
    ) -> Frame:
        """Fetch (or reuse cache) and parse into a Frame."""
        raw = self.fetch_shares_frame_raw(year, quarter, fetch_date=fetch_date)
        return parse_frame(raw)
