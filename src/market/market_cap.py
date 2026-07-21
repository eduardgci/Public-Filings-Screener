"""Market cap = shares outstanding (XBRL frames) x price (yfinance/Stooq),
as-of dates stamped, D1 band filter applied from config (methodology.md
WP-2b item 4). Market cap is computed here, never read from a vendor field.

DIVISION OF LABOR: the band bounds (`floor_usd`/`ceiling_usd`) are read from
config/thresholds.yaml (D1) exactly as exclusions.py already does for the
market_cap stage — this module does not choose or hardcode the band, it
only computes the raw number the existing exclusions.market_cap stage
gates on. See src/universe/exclusions.py's Stage 6 for where the actual
inclusive-band comparison lives; this module's `band_check()` is offered as
a convenience for callers that want a pre-check outside that pipeline stage
but defers to the identical inclusive-bounds rule.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class MarketCapResult:
    cik: str
    ticker: str
    shares: float | None
    shares_frame_used: str | None
    price: float | None
    price_as_of: str | None
    price_source: str | None
    market_cap: float | None
    is_multi_class_shares: bool = False


def compute_market_cap(
    cik: str,
    ticker: str,
    shares: float | None,
    shares_frame_used: str | None,
    price: float | None,
    price_as_of: str | None,
    price_source: str | None,
    is_multi_class_shares: bool = False,
) -> MarketCapResult:
    """Multiply shares x price. Returns market_cap=None (not 0 or a raised
    error) if either input is missing — missing-data rows are surfaced by
    the exclusions engine's existing data-quality-notes pattern (Stage 6:
    "market_cap missing: cannot evaluate cap-band gate"), never silently
    dropped or defaulted to a guessed value.
    """
    market_cap = shares * price if shares is not None and price is not None else None
    return MarketCapResult(
        cik=cik,
        ticker=ticker,
        shares=shares,
        shares_frame_used=shares_frame_used,
        price=price,
        price_as_of=price_as_of,
        price_source=price_source,
        market_cap=market_cap,
        is_multi_class_shares=is_multi_class_shares,
    )


def band_check(market_cap: float | None, floor_usd: float, ceiling_usd: float) -> bool | None:
    """Inclusive D1 band check: floor <= market_cap <= ceiling.

    Returns None (not True/False) when market_cap is None, so callers don't
    mistake "unknown" for "fails the band" — mirrors exclusions.py's
    existing missing-market-cap handling (surfaced as a data-quality note,
    not excluded on that basis alone).
    """
    if market_cap is None:
        return None
    return floor_usd <= market_cap <= ceiling_usd
