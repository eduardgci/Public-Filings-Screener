"""Funnel accounting (WP-5 item 3): per-stage counts, core-resolved through
each gate to survivors. Every excluded name's failing gate(s) are recorded
in the caller's output CSV (see run.py) -- this module only aggregates
counts and renders the funnel narrative; it does not decide anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from src.screen.gates import GATE_ORDER, GateOutcome

STAGE_LABELS = {
    "universe": "Universe survivors (metrics.csv rows)",
    "core_resolved": "Core-resolved (revenue, net_income, cfo all present)",
    "gross_margin": "Pass gross-margin gate (D2)",
    "valuation_pe": "Pass valuation P/E gate (D4/D5-AMENDED)",
    "fcf": "Pass FCF gate (D7)",
    "leverage": "Pass leverage gate (D7 extension -- NULL in v1, not applied)",
    "interest_coverage": "Pass interest-coverage gate (D7 extension -- NULL in v1, not applied)",
    "survivors": "Survivors (pass every APPLIED gate)",
}


@dataclass
class FunnelStats:
    universe_total: int = 0
    core_resolved: int = 0
    core_missing: int = 0
    stage_pass: dict[str, int] = field(default_factory=dict)   # gate name -> count that PASSED that gate
    stage_fail: dict[str, int] = field(default_factory=dict)
    stage_not_applied: dict[str, int] = field(default_factory=dict)
    survivors: int = 0


def compute_funnel(outcomes: list[GateOutcome]) -> FunnelStats:
    stats = FunnelStats(universe_total=len(outcomes))
    for name in GATE_ORDER:
        stats.stage_pass[name] = 0
        stats.stage_fail[name] = 0
        stats.stage_not_applied[name] = 0

    for oc in outcomes:
        if not oc.core_ok:
            stats.core_missing += 1
        else:
            stats.core_resolved += 1

        for name in GATE_ORDER:
            g = oc.gates.get(name)
            if g is None:
                continue
            if g.passed is True:
                stats.stage_pass[name] += 1
            elif g.passed is False:
                stats.stage_fail[name] += 1
            else:
                stats.stage_not_applied[name] += 1

        if oc.survives_all_applied_gates:
            stats.survivors += 1
    return stats


def render_funnel_markdown(stats: FunnelStats, config_snapshot_label: str = "") -> str:
    lines = [
        "# Screen funnel (WP-5)",
        "",
        f"Generated: {date.today().isoformat()}" + (f" — config: {config_snapshot_label}" if config_snapshot_label else ""),
        "",
        "Mechanically produced. No threshold, judgment, or ranking-by-opinion",
        "occurs in this file -- gates read exclusively from config/thresholds.yaml.",
        "",
        "| Stage | Count | Note |",
        "|---|---|---|",
        f"| {STAGE_LABELS['universe']} | {stats.universe_total} | |",
        f"| Core-resolved | {stats.core_resolved} | revenue, net_income, cfo all present |",
        f"| Core-missing (fails every gate, reason recorded) | {stats.core_missing} | |",
    ]
    for name in GATE_ORDER:
        p, f, na = stats.stage_pass[name], stats.stage_fail[name], stats.stage_not_applied[name]
        label = STAGE_LABELS.get(name, name)
        if na == stats.universe_total:
            lines.append(f"| {label} | not applied (config null) | "
                         f"{na}/{na} names -- metric still computed+carried where resolvable, "
                         "unused as a gate |")
        else:
            lines.append(f"| {label} | pass={p}, fail={f}, not_applied={na} | |")
    lines.append(f"| **{STAGE_LABELS['survivors']}** | **{stats.survivors}** | pass every gate that IS applied |")
    lines.append("")
    lines.append("Note: leverage and interest-coverage gates are NULL in the v1 config "
                 "(`fcf_gate.leverage_ceiling_net_debt_ebitda`, `fcf_gate.interest_coverage_min`) "
                 "-- every name is recorded `not_applied` for these two stages, not a silent pass "
                 "and not an auto-fail. Both metrics are still carried in screen_results.csv.")
    return "\n".join(lines)
