"""WP-1 Definition-of-Done command: fetch + cache companyfacts for a fixed
5-ticker demo list.

Run: python -m src.fundamentals.fetch_demo

This is deliberately NOT universe assembly (WP-2) — the 5 tickers below are a
fixed, hardcoded smoke-test list to prove the fetch+cache+rate-limit+retry
machinery works end to end, nothing more. Selecting them required no
judgment about "real opportunities": they're simply five NYSE/Nasdaq
consumer-staples names with well-known CIKs, picked only so the demo has
recognizable, verifiable output.
"""

from __future__ import annotations

import sys

from src.config import get_edgar_user_agent
from src.fundamentals.edgar_client import EdgarClient
from src.fundamentals.errors import ConfigError

# Ticker -> CIK, verified against SEC EDGAR company profile lookups on
# 2026-07-08. Not a universe, not a shortlist — just five real, well-known
# small/mid-cap consumer-staples tickers for a repeatable smoke test.
DEMO_TICKERS: dict[str, int] = {
    "FIZZ": 69891,     # National Beverage Corp.
    "SMPL": 1702744,   # The Simply Good Foods Company
    "HAIN": 910406,    # The Hain Celestial Group, Inc.
    "JJSF": 785956,    # J&J Snack Foods Corp.
    "CENT": 887733,    # Central Garden & Pet Company
}


def main() -> int:
    try:
        user_agent = get_edgar_user_agent()
        client = EdgarClient(user_agent=user_agent)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Fetching company_tickers.json ...")
    client.fetch_company_tickers()
    print("  ok (cached in data/raw/company_tickers/)")

    print(f"Fetching companyfacts for {len(DEMO_TICKERS)} demo tickers ...")
    outcomes = client.fetch_company_facts_batch(DEMO_TICKERS)

    ok_count = sum(1 for o in outcomes if o.ok)
    fail_count = len(outcomes) - ok_count
    for outcome in outcomes:
        if outcome.ok:
            cache_note = "from cache" if outcome.from_cache else "fetched"
            print(f"  {outcome.key}: ok ({cache_note})")
        else:
            print(f"  {outcome.key}: FAILED - {outcome.error.to_message()}", file=sys.stderr)

    print(f"\n{ok_count}/{len(outcomes)} succeeded, {fail_count} failed.")
    return 0 if fail_count == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
