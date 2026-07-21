"""Screen gates (WP-5, methodology.md Phase 2 / D2, D4-D7).

DIVISION OF LABOR: this module applies gates exactly as configured in
`config/thresholds.yaml`. It never hardcodes a threshold, never decides a
company is "real," and never silently passes a NULL input — a gate whose
input is unavailable FAILS with a stated reason (never a silent pass, per
the WP-5 spec). Output is a mechanically ranked audit queue, not a verdict.

Gates applied (core-resolved rows only; a core-missing row fails every gate
with reason "core inputs unresolvable"):

  - GM gate       : gross_margin_ttm >= gross_margin.min (D2)
  - PE gate       : trailing_pe_mcap < valuation.pe_max (D4/D5-AMENDED — the
                    gate-facing P/E is trailing_pe_mcap, NOT the EPS-based
                    trailing_pe; see methodology.md D5 and methodology.md
                    "Post-reconciliation amendments")
  - FCF gate      : TTM FCF (CFO - capex) > 0 AND CFO > 0 AND FCF positive in
                    a majority of the last `fcf_gate.lookback_years` fiscal
                    years (D7)
  - Leverage gate : net_debt_ebitda <= fcf_gate.leverage_ceiling_net_debt_ebitda
                    -- NULL in the v1 config, so THIS GATE IS NOT APPLIED in
                    this run (every row passes it as "not gated", not as an
                    auto-fail or a silent pass on missing data — see the
                    null-gate policy note below).
  - Coverage gate : interest_coverage >= fcf_gate.interest_coverage_min --
                    same null-in-v1 treatment as the leverage gate.

STALENESS: a gate input drawn from a TTM flow whose period_end lags the
name's primary/anchor period (src/screen/data.py::is_flow_stale, mirroring
the 120-day threshold src/metrics/dq.py already uses for DQ surfacing) is
treated as UNAVAILABLE for gating purposes, exactly like a missing tag --
even though the frozen metrics.csv cell holds a computed (but stale-input)
number. This closes a real gap: the existing staleness guard (550d) covers
balance-sheet INSTANTS only, but TTM flows can also go stale independently
-- e.g. an interest_expense figure carried over from a stale filing can
make interest_coverage numerically defined but unusable, so flow period_end
must be checked before trusting any TTM-flow-derived gate input.
Verified against the frozen run: trailing_pe_mcap net_income input is stale
(>120d vs anchor) for 4 names (NRC, ESOA, PNRG, FOSL) and interest_coverage's
interest-expense input is stale for 6 names (HRB, LEN, LEN-B, PNRG, ASTS,
BAER) -- both now gate-fail with an explicit staleness reason rather than
using the numeric value silently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from src.screen.data import ScreenInput, flow_anchor, is_flow_stale

# --- null-gate policy (leverage / interest coverage), read from config -----
# thresholds.yaml v1: fcf_gate.leverage_ceiling_net_debt_ebitda = null and
# fcf_gate.interest_coverage_min = null. Per the WP-5 spec: "this means NO
# gate is applied on net_debt_ebitda or interest_coverage in this run, not a
# gate that auto-fails everything." Both metrics are still computed and
# carried into screen_results.csv (unused as gates) so a future config
# revision can turn a real ceiling/floor on without a code rewrite.
NULL_GATE_NOT_APPLIED = "not gated (threshold is null in config v1)"


@dataclass
class GateResult:
    name: str
    passed: Optional[bool]  # True/False, or None when the gate is not applied at all (null config)
    reason: str = ""
    value: Optional[float] = None


@dataclass
class GateOutcome:
    ticker: str
    gates: dict[str, GateResult] = field(default_factory=dict)
    net_debt_ebitda_value: Optional[float] = None
    interest_coverage_value: Optional[float] = None
    core_ok: bool = True  # explicit flag (not inferred from gate reason strings)

    @property
    def survives_all_applied_gates(self) -> bool:
        """True iff every gate that IS applied (passed is not None) passed."""
        applied = [g for g in self.gates.values() if g.passed is not None]
        return bool(applied) and all(g.passed for g in applied)

    @property
    def failing_gates(self) -> list[str]:
        return [name for name, g in self.gates.items() if g.passed is False]


def _core_missing_outcome(si: ScreenInput, gate_names: list[str], thresholds: dict) -> GateOutcome:
    reason = ("companyfacts unavailable in frozen cache" if si.load_note
              else f"core inputs unresolvable: {', '.join(si.core_missing)}")
    gates = {}
    for name in gate_names:
        # A gate whose threshold is globally NULL in config (leverage,
        # interest_coverage in v1) stays `not_applied` even for a
        # core-missing row -- it is not being applied to ANYONE this run,
        # core-resolved or not, so failing it here would misrepresent a
        # config-inert gate as an active one. Applied gates still fail with
        # the core-missing reason (never a silent pass, per spec).
        if name == "leverage" and thresholds["fcf_gate"].get("leverage_ceiling_net_debt_ebitda") is None:
            gates[name] = GateResult(name, None, NULL_GATE_NOT_APPLIED)
        elif name == "interest_coverage" and thresholds["fcf_gate"].get("interest_coverage_min") is None:
            gates[name] = GateResult(name, None, NULL_GATE_NOT_APPLIED)
        else:
            gates[name] = GateResult(name, False, reason)
    return GateOutcome(ticker=si.ticker, gates=gates, core_ok=False)


def gate_gross_margin(si: ScreenInput, thresholds: dict) -> GateResult:
    gm_min = float(thresholds["gross_margin"]["min"])
    if si.metric_set is None or not si.core_ok:
        return GateResult("gross_margin", False, "core inputs unresolvable")
    met = si.metric_set.metrics.get("gross_margin_ttm")
    if met is None or met.value is None:
        reason = met.note if met is not None else "gross_margin_ttm not computed"
        return GateResult("gross_margin", False, f"input unavailable: {reason}")
    passed = met.value >= gm_min
    return GateResult("gross_margin", passed,
                      f"gross_margin_ttm={met.value:.4f} {'>=' if passed else '<'} min={gm_min}",
                      value=met.value)


def gate_valuation_pe(si: ScreenInput, thresholds: dict) -> GateResult:
    """D5-AMENDED: gate-facing P/E is trailing_pe_mcap (market_cap / TTM GAAP
    net income), NOT the EPS-based trailing_pe cross-check column."""
    pe_max = float(thresholds["valuation"]["pe_max"])
    if si.metric_set is None or not si.core_ok or si.bundle is None:
        return GateResult("valuation_pe", False, "core inputs unresolvable")
    met = si.metric_set.metrics.get("trailing_pe_mcap")
    if met is None or met.value is None:
        reason = met.note if met is not None else "trailing_pe_mcap not computed"
        return GateResult("valuation_pe", False, f"input unavailable: {reason}")
    # Stale-flow guard: trailing_pe_mcap's numerator input is net_income (a
    # TTM flow); if its period_end lags the anchor period, the ratio is
    # computed but built on stale data -- treat as unavailable for gating.
    stale_days = int(thresholds.get("screen_staleness", {}).get("flow_stale_days", 120))
    anchor = flow_anchor(si.bundle)
    ni_period_end = si.bundle.net_income.period_end
    if is_flow_stale(ni_period_end, anchor, stale_days=stale_days):
        lag = (anchor - ni_period_end).days if anchor and ni_period_end else None
        return GateResult("valuation_pe", False,
                          f"input unavailable: net_income period_end {ni_period_end} stale vs "
                          f"anchor {anchor} ({lag}d lag > {stale_days}d threshold) -- trailing_pe_mcap "
                          "not trusted for gating")
    passed = met.value < pe_max
    return GateResult("valuation_pe", passed,
                      f"trailing_pe_mcap={met.value:.4f} {'<' if passed else '>='} pe_max={pe_max}",
                      value=met.value)


def _fcf_history_majority_positive(si: ScreenInput, lookback_years: int) -> tuple[Optional[bool], str]:
    if si.bundle is None or not si.bundle.fcf_history:
        return None, "FCF history unavailable"
    hist = sorted(si.bundle.fcf_history, key=lambda t: t[0], reverse=True)[:lookback_years]
    if len(hist) < lookback_years:
        return None, (f"FCF history covers only {len(hist)}/{lookback_years} required fiscal years "
                      "-- input unavailable")
    n_pos = sum(1 for (_fye, fcf, _cfo, _capex) in hist if fcf > 0)
    majority = n_pos > len(hist) / 2
    years = ", ".join(f"{fye}:{'pos' if fcf > 0 else 'neg/zero'}" for (fye, fcf, _c, _x) in hist)
    return majority, f"{n_pos}/{len(hist)} of last {lookback_years} FY positive ({years})"


def gate_fcf(si: ScreenInput, thresholds: dict) -> GateResult:
    """D7: positive TTM FCF (CFO-capex>0) AND positive CFO AND FCF positive
    in a majority of the last `lookback_years` fiscal years."""
    cfg = thresholds["fcf_gate"]
    lookback_years = int(cfg["lookback_years"])
    if si.metric_set is None or not si.core_ok or si.bundle is None:
        return GateResult("fcf", False, "core inputs unresolvable")

    b = si.bundle
    reasons = []

    # (a) TTM FCF > 0
    ttm_met = None
    fcf_ttm_val: Optional[float] = None
    if b.cfo.value is None:
        reasons.append("input unavailable: CFO (TTM) unresolved")
        ttm_ok = False
    elif b.capex.value is None:
        reasons.append("input unavailable: capex (TTM) unresolved")
        ttm_ok = False
    else:
        fcf_ttm_val = b.cfo.value - b.capex.value
        ttm_ok = bool(cfg.get("ttm_positive", True)) is False or fcf_ttm_val > 0
        reasons.append(f"TTM FCF={fcf_ttm_val:,.0f} {'>' if ttm_ok else '<='} 0")

    # (b) CFO > 0
    if b.cfo.value is None:
        cfo_ok = False
        if "input unavailable: CFO (TTM) unresolved" not in reasons:
            reasons.append("input unavailable: CFO (TTM) unresolved")
    else:
        cfo_required = bool(cfg.get("cfo_positive", True))
        cfo_ok = (not cfo_required) or (b.cfo.value > 0)
        reasons.append(f"TTM CFO={b.cfo.value:,.0f} {'>' if cfo_ok else '<='} 0")

    # (c) majority-positive over lookback window
    if bool(cfg.get("majority_positive", True)):
        maj_ok, maj_reason = _fcf_history_majority_positive(si, lookback_years)
        reasons.append(maj_reason)
    else:
        maj_ok = True

    if b.cfo.value is None or b.capex.value is None:
        overall = False
    elif maj_ok is None:
        overall = False  # majority-positive input unavailable => gate fails, never a silent pass
    else:
        overall = ttm_ok and cfo_ok and maj_ok

    return GateResult("fcf", overall, "; ".join(reasons), value=fcf_ttm_val)


def gate_leverage(si: ScreenInput, thresholds: dict) -> GateResult:
    """net_debt_ebitda ceiling. NULL in v1 config -> not applied (passed=None).
    Value is still carried for screen_results.csv."""
    ceiling = thresholds["fcf_gate"].get("leverage_ceiling_net_debt_ebitda")
    val = None
    if si.metric_set is not None:
        met = si.metric_set.metrics.get("net_debt_ebitda")
        if met is not None:
            val = met.value
    if ceiling is None:
        return GateResult("leverage", None, NULL_GATE_NOT_APPLIED, value=val)
    if val is None:
        reason = met.note if (si.metric_set and (met := si.metric_set.metrics.get("net_debt_ebitda"))) else "net_debt_ebitda not computed"
        return GateResult("leverage", False, f"input unavailable: {reason}")
    passed = val <= float(ceiling)
    return GateResult("leverage", passed,
                      f"net_debt_ebitda={val:.4f} {'<=' if passed else '>'} ceiling={ceiling}",
                      value=val)


def gate_interest_coverage(si: ScreenInput, thresholds: dict) -> GateResult:
    """interest_coverage floor. NULL in v1 config -> not applied (passed=None).
    Value still carried. Stale-flow guard applies (interest expense is a TTM
    flow input) even while the gate itself is inert in v1, so the carried
    value/flag is trustworthy the moment a future config turns this gate on."""
    floor = thresholds["fcf_gate"].get("interest_coverage_min")
    stale_days = int(thresholds.get("screen_staleness", {}).get("flow_stale_days", 120))
    val = None
    stale_note = None
    if si.metric_set is not None and si.bundle is not None:
        met = si.metric_set.metrics.get("interest_coverage")
        if met is not None:
            val = met.value
            anchor = flow_anchor(si.bundle)
            ie_period_end = si.bundle.interest_expense.period_end
            if val is not None and is_flow_stale(ie_period_end, anchor, stale_days=stale_days):
                lag = (anchor - ie_period_end).days if anchor and ie_period_end else None
                stale_note = (f"interest_expense period_end {ie_period_end} stale vs anchor "
                              f"{anchor} ({lag}d lag > {stale_days}d threshold)")
                val = None  # treated as unavailable for gating purposes even though computed

    if floor is None:
        reason = NULL_GATE_NOT_APPLIED + (f"; note: {stale_note}" if stale_note else "")
        return GateResult("interest_coverage", None, reason, value=val)
    if val is None:
        reason = stale_note or "input unavailable: interest_coverage not computed"
        return GateResult("interest_coverage", False, f"input unavailable: {reason}")
    passed = val >= float(floor)
    return GateResult("interest_coverage", passed,
                      f"interest_coverage={val:.4f} {'>=' if passed else '<'} floor={floor}",
                      value=val)


GATE_ORDER = ["gross_margin", "valuation_pe", "fcf", "leverage", "interest_coverage"]


def evaluate_gates(si: ScreenInput, thresholds: dict) -> GateOutcome:
    """Apply every gate to one name. core-missing / companyfacts-unavailable
    rows fail every gate explicitly (never dropped, never silently passed)."""
    if not si.core_ok or si.bundle is None:
        return _core_missing_outcome(si, GATE_ORDER, thresholds)

    gm = gate_gross_margin(si, thresholds)
    pe = gate_valuation_pe(si, thresholds)
    fcf = gate_fcf(si, thresholds)
    lev = gate_leverage(si, thresholds)
    cov = gate_interest_coverage(si, thresholds)

    return GateOutcome(
        ticker=si.ticker,
        gates={"gross_margin": gm, "valuation_pe": pe, "fcf": fcf,
              "leverage": lev, "interest_coverage": cov},
        net_debt_ebitda_value=lev.value,
        interest_coverage_value=cov.value,
    )
