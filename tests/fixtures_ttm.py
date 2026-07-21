"""SYNTHETIC companyfacts builders for WP-3 TTM / metric tests.

** THESE ARE SYNTHETIC. ** Same prohibition as tests/fixtures/README.md: the
numeric values here are hand-built to exercise stitching mechanics (quarter
tiling, YTD differencing, fiscal-year changes, restatement preference,
missing-quarter gaps, duplicate tags, D3 fallback, dei multi-class summing).
They are NOT recorded SEC data and MUST NOT be cited for the 5-name
reconciliation, which runs against live EDGAR on a machine with live network access.

The builders emit payloads in the real `companyfacts` shape
({"cik", "entityName", "facts": {"us-gaap"|"dei": {concept: {"units": {...}}}}})
so the production code path is exercised unchanged.
"""

from __future__ import annotations


def fact(start, end, val, accn, filed, fp="Q1", form="10-Q"):
    d = {"end": end, "val": val, "accn": accn, "filed": filed, "fp": fp, "form": form}
    if start is not None:
        d["start"] = start
    return d


def instant_fact(end, val, accn, filed, fp="Q1", form="10-Q"):
    return {"end": end, "val": val, "accn": accn, "filed": filed, "fp": fp, "form": form}


def companyfacts(concepts_usgaap=None, concepts_dei=None, cik=1234567, name="SYNTH CO"):
    facts = {}
    if concepts_usgaap:
        facts["us-gaap"] = concepts_usgaap
    if concepts_dei:
        facts["dei"] = concepts_dei
    return {"cik": cik, "entityName": name, "facts": facts}


def usd_concept(facts_list):
    return {"units": {"USD": facts_list}}


def eps_concept(facts_list):
    return {"units": {"USD/shares": facts_list}}


def shares_concept(facts_list):
    return {"units": {"shares": facts_list}}


# --- ready-made scenarios ---------------------------------------------------

def four_discrete_quarters(concept="Revenues", vals=(100, 110, 120, 130), accn="acc-1",
                           filed="2026-02-01"):
    """Four contiguous calendar quarters of 2025 -> TTM = sum(vals)."""
    q = [
        fact("2025-01-01", "2025-03-31", vals[0], accn, filed, "Q1"),
        fact("2025-04-01", "2025-06-30", vals[1], accn, filed, "Q2"),
        fact("2025-07-01", "2025-09-30", vals[2], accn, filed, "Q3"),
        fact("2025-10-01", "2025-12-31", vals[3], accn, filed, "Q4"),
    ]
    return usd_concept(q)


def ytd_ladder(concept="Revenues", quarters=(100, 110, 120, 130), accn="acc-1",
               filed="2026-02-01"):
    """YTD cumulative ladder (Q1, 6mo, 9mo, FY) all sharing 2025-01-01 start.
    Differencing must recover `quarters`. TTM = sum(quarters)."""
    c = quarters
    cum = [c[0], c[0] + c[1], c[0] + c[1] + c[2], sum(c)]
    ladder = [
        fact("2025-01-01", "2025-03-31", cum[0], accn, filed, "Q1", "10-Q"),
        fact("2025-01-01", "2025-06-30", cum[1], accn, filed, "Q2", "10-Q"),
        fact("2025-01-01", "2025-09-30", cum[2], accn, filed, "Q3", "10-Q"),
        fact("2025-01-01", "2025-12-31", cum[3], accn, filed, "FY", "10-K"),
    ]
    return usd_concept(ladder)
