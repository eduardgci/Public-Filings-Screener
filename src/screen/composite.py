"""Composite score (WP-5, D8): equal-weight, rank-normalized. Ranks gate
survivors only; never decides which survivor is "real" (division of labor).

Components (thresholds.yaml composite_score.components, D8):
  - fcf_yield              (higher better)
  - roic                   (higher better)
  - gm_stddev_5y inverted  (lower raw sigma = better stability -> inverted)
  - net_debt_ebitda inverted (lower leverage = better -> inverted)

Rank-normalization: within the survivor set, each component is converted to
a percentile rank in [0, 1] (1 = best). A survivor missing a component's
input gets that component's rank based on the AVAILABLE population only
(never imputed/guessed) and the missing component is flagged on the record
-- "not silently dropped" means the composite still computes from whatever
components ARE available for that name, with the missing ones documented,
rather than refusing to rank the name at all. (If ALL four components are
missing, the name is not ranked -- surfaced with a reason, not scored.)

Ties are broken deterministically: first by composite score descending,
then by ticker ascending (alphabetical) -- stated in the WP-5 spec.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from src.screen.data import ScreenInput

COMPONENTS = ["fcf_yield", "roic", "gm_stability_inverted", "net_leverage_inverted"]


@dataclass
class ComponentValue:
    name: str
    raw: Optional[float]  # the underlying metric value actually used (already inverted where applicable)
    available: bool


@dataclass
class CompositeRow:
    ticker: str
    components: dict[str, ComponentValue] = field(default_factory=dict)
    component_ranks: dict[str, Optional[float]] = field(default_factory=dict)  # percentile in [0,1], 1=best
    score: Optional[float] = None
    n_components_available: int = 0
    rank: Optional[int] = None


def _extract_components(si: ScreenInput) -> dict[str, ComponentValue]:
    ms = si.metric_set
    out = {}

    fcf_yield_met = ms.metrics.get("fcf_yield") if ms else None
    out["fcf_yield"] = ComponentValue("fcf_yield",
                                      fcf_yield_met.value if fcf_yield_met else None,
                                      bool(fcf_yield_met and fcf_yield_met.value is not None))

    roic_met = ms.metrics.get("roic") if ms else None
    out["roic"] = ComponentValue("roic",
                                 roic_met.value if roic_met else None,
                                 bool(roic_met and roic_met.value is not None))

    gm_sigma_met = ms.metrics.get("gm_stddev_5y") if ms else None
    gm_sigma = gm_sigma_met.value if gm_sigma_met else None
    # invert: lower sigma (more stable GM) should rank better, so we rank on
    # -sigma (higher = better, consistent with the other three components).
    out["gm_stability_inverted"] = ComponentValue("gm_stability_inverted",
                                                   (-gm_sigma if gm_sigma is not None else None),
                                                   gm_sigma is not None)

    ndebitda_met = ms.metrics.get("net_debt_ebitda") if ms else None
    ndebitda = ndebitda_met.value if ndebitda_met else None
    out["net_leverage_inverted"] = ComponentValue("net_leverage_inverted",
                                                   (-ndebitda if ndebitda is not None else None),
                                                   ndebitda is not None)
    return out


def _percentile_ranks(values: list[tuple[str, float]]) -> dict[str, float]:
    """values: list of (ticker, raw_value), higher raw_value = better.
    Returns {ticker: percentile in [0,1]}, 1.0 = best. Ties get the same
    (average) percentile -- standard rank-normalization, deterministic given
    a fixed input order (we additionally sort by ticker for determinism)."""
    if not values:
        return {}
    ordered = sorted(values, key=lambda kv: (kv[1], kv[0]))  # ascending value, ticker tiebreak
    n = len(ordered)
    # average rank for ties (0-indexed position averaged across the tie group)
    ranks: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and ordered[j + 1][1] == ordered[i][1]:
            j += 1
        avg_pos = (i + j) / 2.0  # 0-indexed average position within the tie block
        pct = avg_pos / (n - 1) if n > 1 else 1.0
        for k in range(i, j + 1):
            ranks[ordered[k][0]] = pct
        i = j + 1
    return ranks


def compute_composite(survivors: list[ScreenInput]) -> list[CompositeRow]:
    """survivors: ScreenInput rows that passed every APPLIED gate. Returns one
    CompositeRow per survivor, ranked descending by score (ties: score desc,
    then ticker asc)."""
    rows = {si.ticker: CompositeRow(ticker=si.ticker) for si in survivors}
    for si in survivors:
        rows[si.ticker].components = _extract_components(si)

    # rank-normalize each component across the survivor population
    for comp_name in COMPONENTS:
        avail = [(t, r.components[comp_name].raw) for t, r in rows.items()
                 if r.components[comp_name].available]
        pct_ranks = _percentile_ranks(avail)
        for t, r in rows.items():
            r.component_ranks[comp_name] = pct_ranks.get(t)  # None if unavailable

    # equal-weight average of available component ranks
    for t, r in rows.items():
        avail_ranks = [v for v in r.component_ranks.values() if v is not None]
        r.n_components_available = len(avail_ranks)
        r.score = (sum(avail_ranks) / len(avail_ranks)) if avail_ranks else None

    ordered = sorted(rows.values(), key=lambda r: (
        r.score is None,          # unranked (no components at all) sort last
        -(r.score or 0.0),        # higher score first
        r.ticker,                 # deterministic tie-break
    ))
    rank = 0
    last_score = object()
    for i, r in enumerate(ordered):
        if r.score is None:
            r.rank = None
            continue
        rank += 1
        r.rank = rank
    return ordered
