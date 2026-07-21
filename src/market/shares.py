"""Shares-outstanding assembly from SEC XBRL frames (methodology.md WP-2b / D11
revision item 2).

Policy implemented here (spec, not a chosen threshold — this is mechanical
"how do we turn one-call-per-quarter frame data into a per-CIK shares
figure", the same category of work as WP-1's zero_pad_cik or WP-2's SIC
range classification, not a D1-D9 dial):

  - Use the most recent instantaneous frame (CY{yyyy}Q{q}I).
  - A CIK missing from that frame falls back one quarter (checked once;
    the spec says "fall back one quarter", not an open-ended search).
  - Dual-/multi-class issuers: cover-page shares facts are tagged per
    class-specific member on a filer's cover page, which the frames API
    surfaces as multiple `data` entries sharing one CIK. Sum all classes'
    share counts per CIK and flag the CIK as multi-class in the output.
  - Record which frame (label) was actually used per CIK, since fallback
    means not every CIK in the same run used the same quarter.

This module consumes FramesClient (fetch+parse only) and adds the
aggregation/fallback policy on top — kept separate the same way
exclusions.py's policy is separate from sic_lookup.py's raw parsing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from src.fundamentals.frames_client import Frame, FramesClient


@dataclass
class SharesOutstanding:
    """Per-CIK shares-outstanding result after fallback + multi-class summing."""

    cik: str
    shares: float | None  # None if not found in primary or fallback frame
    frame_used: str | None  # e.g. "CY2026Q1I" or "CY2025Q4I"; None if not found
    is_multi_class: bool = False
    class_count: int = 1
    as_of_dates: list[str] = field(default_factory=list)  # cover-page instant date(s) summed


def most_recent_completed_quarter(as_of: date) -> tuple[int, int]:
    """Return (year, quarter) for the most recently COMPLETED calendar
    quarter as of `as_of`. XBRL frames are published after quarter close
    with a filing lag, so "most recent instantaneous frame" in practice
    means the last fully-elapsed quarter, not the quarter `as_of` falls in
    (which would mostly be empty/sparse this early in the quarter).
    """
    q_of_today = (as_of.month - 1) // 3 + 1
    year = as_of.year
    quarter = q_of_today - 1
    if quarter == 0:
        quarter = 4
        year -= 1
    return year, quarter


def previous_quarter(year: int, quarter: int) -> tuple[int, int]:
    quarter -= 1
    if quarter == 0:
        quarter = 4
        year -= 1
    return year, quarter


def aggregate_shares_by_cik(frame: Frame) -> dict[str, SharesOutstanding]:
    """Sum share-class facts per CIK within a single frame. A CIK with more
    than one fact in `frame.facts` is a multi-class filer per the frames
    API's cover-page-per-class tagging (module docstring)."""
    by_cik: dict[str, list] = {}
    for fact in frame.facts:
        by_cik.setdefault(fact.cik, []).append(fact)

    result: dict[str, SharesOutstanding] = {}
    for cik, facts in by_cik.items():
        total = sum(f.value for f in facts)
        result[cik] = SharesOutstanding(
            cik=cik,
            shares=total,
            frame_used=frame.frame_label,
            is_multi_class=len(facts) > 1,
            class_count=len(facts),
            as_of_dates=[f.end_date for f in facts if f.end_date],
        )
    return result


def fetch_shares_outstanding(
    frames_client: FramesClient,
    ciks: list[str],
    as_of: date | None = None,
    fetch_date: date | None = None,
) -> tuple[dict[str, SharesOutstanding], list[str]]:
    """Fetch the most recent completed-quarter frame, fall back one quarter
    for CIKs missing from it, and return (results_by_cik, notes).

    `ciks` should be the post-exchange/SIC/filer-type-filter survivor set —
    per spec item 3, this pipeline never prices/shares-fetches the full
    ~7,000-name raw universe, only names that already cleared the free
    filters. Two frame calls total (primary + fallback), not one call per
    CIK — that's the entire point of using the frames endpoint.
    """
    as_of = as_of or fetch_date or date.today()
    primary_year, primary_quarter = most_recent_completed_quarter(as_of)
    fallback_year, fallback_quarter = previous_quarter(primary_year, primary_quarter)

    notes: list[str] = []
    wanted = set(ciks)

    primary_frame = frames_client.fetch_shares_frame(primary_year, primary_quarter, fetch_date=fetch_date)
    primary_by_cik = aggregate_shares_by_cik(primary_frame)

    results: dict[str, SharesOutstanding] = {}
    missing: list[str] = []
    for cik in wanted:
        hit = primary_by_cik.get(cik)
        if hit is not None:
            results[cik] = hit
        else:
            missing.append(cik)

    if missing:
        fallback_frame = frames_client.fetch_shares_frame(
            fallback_year, fallback_quarter, fetch_date=fetch_date
        )
        fallback_by_cik = aggregate_shares_by_cik(fallback_frame)
        still_missing: list[str] = []
        for cik in missing:
            hit = fallback_by_cik.get(cik)
            if hit is not None:
                results[cik] = hit
                notes.append(
                    f"{cik}: shares outstanding not in primary frame "
                    f"{primary_frame.frame_label}, used fallback frame {fallback_frame.frame_label}"
                )
            else:
                still_missing.append(cik)
                results[cik] = SharesOutstanding(cik=cik, shares=None, frame_used=None)

        if still_missing:
            notes.append(
                f"{len(still_missing)} CIK(s) missing shares outstanding in both "
                f"{primary_frame.frame_label} and fallback {fallback_frame.frame_label}: "
                + ", ".join(still_missing)
            )

    multi_class = [cik for cik, r in results.items() if r.is_multi_class]
    if multi_class:
        notes.append(
            f"{len(multi_class)} CIK(s) are multi-class filers (summed across share "
            f"classes' cover-page facts): " + ", ".join(sorted(multi_class))
        )

    return results, notes
