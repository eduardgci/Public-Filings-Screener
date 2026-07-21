"""On-disk JSON cache for EDGAR responses, keyed by CIK + fetch date.

Rationale: methodology.md WP-1 requires "on-disk cache in data/raw/ keyed by
CIK + fetch date (never re-fetch same day)." Date-granularity (not
request-granularity) is a deliberate, cheap way to respect EDGAR fair-access
without needing HTTP caching headers (ETag/If-Modified-Since) at this scope —
see LIMITATIONS.md for the tradeoff this implies.

File layout: data/raw/<kind>/<key>__<YYYY-MM-DD>.json
`kind` separates the two endpoint types (company_tickers vs companyfacts) so
they never collide; `key` is the CIK (10-digit, zero-padded) for companyfacts
or the literal string "company_tickers" for the ticker map.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path


@dataclass
class CacheResult:
    hit: bool
    data: dict | list | None
    path: Path


class EdgarCache:
    def __init__(self, cache_dir: Path | str) -> None:
        self.cache_dir = Path(cache_dir)

    def _path(self, kind: str, key: str, fetch_date: date) -> Path:
        safe_key = key.replace("/", "_")
        return self.cache_dir / kind / f"{safe_key}__{fetch_date.isoformat()}.json"

    def get(self, kind: str, key: str, fetch_date: date) -> CacheResult:
        path = self._path(kind, key, fetch_date)
        if not path.exists():
            return CacheResult(hit=False, data=None, path=path)
        try:
            with path.open("r", encoding="utf-8") as f:
                return CacheResult(hit=True, data=json.load(f), path=path)
        except json.JSONDecodeError:
            # A corrupt cache file must not silently look like a cache miss
            # that then re-fetches forever, nor crash the whole run — treat
            # as a miss for this call but let the caller know via `hit=False`
            # combined with the file existing; malformed-JSON handling is
            # covered explicitly in tests/test_cache.py.
            return CacheResult(hit=False, data=None, path=path)

    def put(self, kind: str, key: str, fetch_date: date, data: dict | list) -> Path:
        path = self._path(kind, key, fetch_date)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f)
        tmp_path.replace(path)  # atomic on POSIX: no torn writes on crash
        return path

    def has_fresh(self, kind: str, key: str, fetch_date: date) -> bool:
        return self._path(kind, key, fetch_date).exists()


def today_utc() -> date:
    # UTC, not local time: EDGAR is a federal system on US Eastern business
    # hours, but pinning the cache key to UTC avoids local-timezone drift
    # across machines running the same pipeline, keeping cache keys deterministic.
    return datetime.now(timezone.utc).date()
