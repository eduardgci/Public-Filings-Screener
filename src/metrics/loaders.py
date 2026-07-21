"""Shared loaders for the metrics stage: cached companyfacts, the price store
frozen by the universe run, and the universe survivor rows. Cache-first and
offline-safe; a live EDGAR fetch is only attempted when a client is passed
(the maintainer's laptop run), never in the sandbox.
"""

from __future__ import annotations

import glob
import json
import os
from datetime import date
from pathlib import Path
from typing import Optional

from src.fundamentals.cik import zero_pad_cik


def latest_companyfacts_path(cik: str, cache_dir: Path | str = "data/raw") -> Optional[Path]:
    cik10 = zero_pad_cik(cik)
    pattern = str(Path(cache_dir) / "companyfacts" / f"{cik10}__*.json")
    matches = sorted(glob.glob(pattern))
    return Path(matches[-1]) if matches else None


def load_companyfacts(
    cik: str, cache_dir: Path | str = "data/raw", client=None, fetch_date: Optional[date] = None
) -> Optional[dict]:
    """Load a CIK's companyfacts from the on-disk cache. If not cached and a
    `client` (EdgarClient) is supplied, fetch live (laptop run) — the client
    writes its own cache. Returns None if unavailable and no client given."""
    path = latest_companyfacts_path(cik, cache_dir)
    if path is not None:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    if client is not None:
        # fetch_company_facts returns the parsed dict on success and RAISES
        # FetchError on failure (see edgar_client docstring) — it does not
        # return a FetchOutcome. A 404 here is a real data outcome (some
        # registrants file no XBRL facts at all): return None and let the
        # caller record it per-name; never crash the batch.
        from src.fundamentals.errors import FetchError

        try:
            return client.fetch_company_facts(cik, fetch_date=fetch_date)
        except FetchError:
            return None
    return None


def latest_price_store(cache_dir: Path | str = "data/raw") -> Optional[Path]:
    matches = sorted(glob.glob(str(Path(cache_dir) / "prices" / "prices_*.json")))
    return Path(matches[-1]) if matches else None


def load_price_store(cache_dir: Path | str = "data/raw") -> dict[str, dict]:
    """{ticker: {'close','as_of','source', ...}} from the newest price file the
    universe run froze. universe.csv carries only price_source/price_as_of, not
    the close itself, so the price value is joined from here (see methodology
    assumption A-PRICE)."""
    path = latest_price_store(cache_dir)
    if path is None:
        return {}
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_universe(path: Path | str = "data/processed/universe.csv", only_survivors: bool = True) -> list[dict]:
    import csv
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if only_survivors:
        rows = [r for r in rows if str(r.get("excluded", "")).strip().lower() == "false"]
    return rows
