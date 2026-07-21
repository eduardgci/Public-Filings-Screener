"""CIK formatting helpers.

SEC's companyfacts endpoint requires a zero-padded 10-digit CIK in the URL
(CIK{10-digit}.json), but company_tickers.json returns CIKs as bare ints.
Centralizing the zero-pad logic avoids off-by-one string bugs scattered
across the client (this is exactly the kind of "non-obvious choice" the
build style calls out — hence its own tested unit).
"""

from __future__ import annotations


def zero_pad_cik(cik: int | str) -> str:
    """Return CIK as a zero-padded 10-digit string, e.g. 320193 -> '0000320193'."""
    cik_str = str(cik).strip()
    if not cik_str.isdigit():
        raise ValueError(f"CIK must be numeric, got: {cik!r}")
    if len(cik_str) > 10:
        raise ValueError(f"CIK has more than 10 digits, got: {cik!r}")
    return cik_str.zfill(10)
