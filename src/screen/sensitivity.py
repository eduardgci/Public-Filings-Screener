"""Threshold sensitivity (WP-5 item 5, D8 sensitivity spec in
config/thresholds.yaml `composite_score.sensitivity`). One-at-a-time sweeps
around each dial: survivor-count and top-20-overlap vs the baseline (v1
config) run. Numbers only -- no recommendation on which value is "right"
(division of labor). Purpose per the spec: show which thresholds the
shortlist is fragile to.

Dials swept (from config, never hardcoded beyond reading the grid values
config itself specifies):
  - gross_margin.min           (composite_score.sensitivity.dial_nudges.gross_margin_min)
  - valuation.pe_max           (...dial_nudges.pe_max)
  - market_cap.floor_usd       (...dial_nudges.market_cap_floor_usd)

CAP-BAND CAVEAT (judgment-call flag for whoever runs it, not resolved here):
market_cap.floor_usd is a D1 UNIVERSE-membership dial, applied upstream in
WP-2/WP-3 (a name below the floor never entered metrics.csv / never got a
market_cap at all -- it was excluded before this stage or its rescue
admission failed the band check). WP-5 cannot re-run universe assembly (no
network, frozen commit), so a floor-nudge here is simulated as an ADDITIONAL
post-hoc filter on the market_cap value already recovered in
src/screen/data.py (join layer) for names that DO have one. This
UNDERSTATES how many additional names a lower floor would truly add,
because rescue-tier names that failed D1-band admission at market_cap.floor
were never assigned a usable market_cap and never got PE/FCF-yield/EV
metrics computed against it in the frozen data -- they cannot be
retroactively rescued here. This directional bias (sensitivity numbers for
the floor dial understate true sensitivity) is reported alongside the
sweep, not hidden.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date
from typing import Optional

from src.screen.composite import compute_composite
from src.screen.data import ScreenInput
from src.screen.gates import GateOutcome, evaluate_gates


@dataclass
class SweepPoint:
    dial: str
    value: float
    survivor_count: int
    top20_overlap: int  # count of baseline top-20 tickers still in this run's top-20
    top20_overlap_pct: float


def _survivors_and_top20(screen_inputs: list[ScreenInput], thresholds: dict,
                         extra_cap_floor: Optional[float] = None) -> tuple[set[str], list[str]]:
    survivors = []
    for si in screen_inputs:
        if extra_cap_floor is not None:
            if si.market_cap is None or si.market_cap < extra_cap_floor:
                continue  # simulated floor nudge (see module caveat)
        oc = evaluate_gates(si, thresholds)
        if oc.survives_all_applied_gates:
            survivors.append(si)
    survivor_tickers = {si.ticker for si in survivors}
    ranked = compute_composite(survivors)
    top20 = [r.ticker for r in ranked if r.rank is not None][:20]
    return survivor_tickers, top20


def run_sensitivity(screen_inputs: list[ScreenInput], thresholds: dict) -> dict:
    """Returns {'baseline': {...}, 'gm_min': [SweepPoint,...], 'pe_max': [...],
    'market_cap_floor_usd': [...]}."""
    sens_cfg = thresholds["composite_score"]["sensitivity"]["dial_nudges"]

    base_survivors, base_top20 = _survivors_and_top20(screen_inputs, thresholds)
    baseline = {
        "gm_min": float(thresholds["gross_margin"]["min"]),
        "pe_max": float(thresholds["valuation"]["pe_max"]),
        "market_cap_floor_usd": float(thresholds["market_cap"]["floor_usd"]),
        "survivor_count": len(base_survivors),
        "top20": base_top20,
    }

    results: dict[str, list[SweepPoint]] = {}

    for gm_val in sens_cfg.get("gross_margin_min", []):
        t = copy.deepcopy(thresholds)
        t["gross_margin"]["min"] = float(gm_val)
        surv, top20 = _survivors_and_top20(screen_inputs, t)
        overlap = len(set(top20) & set(base_top20))
        results.setdefault("gm_min", []).append(SweepPoint(
            "gm_min", float(gm_val), len(surv), overlap,
            overlap / len(base_top20) if base_top20 else 0.0,
        ))

    for pe_val in sens_cfg.get("pe_max", []):
        t = copy.deepcopy(thresholds)
        t["valuation"]["pe_max"] = float(pe_val)
        surv, top20 = _survivors_and_top20(screen_inputs, t)
        overlap = len(set(top20) & set(base_top20))
        results.setdefault("pe_max", []).append(SweepPoint(
            "pe_max", float(pe_val), len(surv), overlap,
            overlap / len(base_top20) if base_top20 else 0.0,
        ))

    for floor_val in sens_cfg.get("market_cap_floor_usd", []):
        surv, top20 = _survivors_and_top20(screen_inputs, thresholds, extra_cap_floor=float(floor_val))
        overlap = len(set(top20) & set(base_top20))
        results.setdefault("market_cap_floor_usd", []).append(SweepPoint(
            "market_cap_floor_usd", float(floor_val), len(surv), overlap,
            overlap / len(base_top20) if base_top20 else 0.0,
        ))

    return {"baseline": baseline, "sweeps": results}


def render_sensitivity_markdown(result: dict) -> str:
    b = result["baseline"]
    lines = [
        "# Threshold sensitivity (WP-5)",
        "",
        f"Generated: {date.today().isoformat()}",
        "",
        "One-at-a-time sweeps around each dial (grid from "
        "`config/thresholds.yaml` `composite_score.sensitivity.dial_nudges`). "
        "Numbers only -- no recommendation on which value is correct "
        "(division of labor). Purpose: show which thresholds the shortlist "
        "is fragile to.",
        "",
        f"**Baseline (v1 config):** gm_min={b['gm_min']}, pe_max={b['pe_max']}, "
        f"market_cap_floor_usd={b['market_cap_floor_usd']:,.0f} -> "
        f"{b['survivor_count']} survivors, top-20 = {len(b['top20'])} names.",
        "",
        "**Cap-band caveat:** the `market_cap_floor_usd` sweep is a post-hoc "
        "filter on names that already have a market_cap in the frozen data; "
        "it cannot retroactively rescue names that failed D1-band admission "
        "upstream (WP-2/WP-3, no network available in this stage to re-run "
        "universe assembly). True sensitivity to a lower floor is understated "
        "here. See src/screen/sensitivity.py module docstring.",
        "",
    ]
    for dial, points in result["sweeps"].items():
        lines.append(f"## {dial}")
        lines.append("")
        lines.append("| value | survivor_count | Δ vs baseline | top-20 overlap | overlap % |")
        lines.append("|---|---|---|---|---|")
        for p in points:
            delta = p.survivor_count - b["survivor_count"]
            val_str = f"{p.value:,.0f}" if dial == "market_cap_floor_usd" else f"{p.value:g}"
            lines.append(f"| {val_str} | {p.survivor_count} | {delta:+d} | "
                         f"{p.top20_overlap}/{len(b['top20'])} | {p.top20_overlap_pct:.0%} |")
        lines.append("")
    return "\n".join(lines)
