"""Funnel accounting tests (WP-5 item 3, item 7). Verifies the funnel adds
up exactly and null-config gates are reported as not_applied, never as a
silent pass or an auto-fail."""

from __future__ import annotations

from src.screen.gates import GateOutcome, GateResult
from src.screen.funnel import compute_funnel


def _outcome(ticker, gm=True, pe=True, fcf=True, lev=None, cov=None, core_ok=True):
    return GateOutcome(
        ticker=ticker,
        gates={
            "gross_margin": GateResult("gross_margin", gm, "r"),
            "valuation_pe": GateResult("valuation_pe", pe, "r"),
            "fcf": GateResult("fcf", fcf, "r"),
            "leverage": GateResult("leverage", lev, "not gated" if lev is None else "r"),
            "interest_coverage": GateResult("interest_coverage", cov, "not gated" if cov is None else "r"),
        },
        core_ok=core_ok,
    )


def test_funnel_counts_add_up_exactly():
    outcomes = [
        _outcome("A", gm=True, pe=True, fcf=True),          # survivor
        _outcome("B", gm=False, pe=True, fcf=True),          # fails gm
        _outcome("C", gm=True, pe=False, fcf=True),          # fails pe
        _outcome("D", gm=True, pe=True, fcf=False),          # fails fcf
        _outcome("E", gm=False, pe=False, fcf=False, core_ok=False),  # core-missing
    ]
    stats = compute_funnel(outcomes)
    assert stats.universe_total == 5
    assert stats.core_resolved == 4
    assert stats.core_missing == 1
    assert stats.stage_pass["gross_margin"] == 3   # A, C, D
    assert stats.stage_fail["gross_margin"] == 2   # B, E
    assert stats.survivors == 1  # only A


def test_null_config_gates_reported_not_applied_never_pass_or_fail():
    outcomes = [_outcome("A"), _outcome("B", core_ok=False)]
    stats = compute_funnel(outcomes)
    assert stats.stage_not_applied["leverage"] == 2
    assert stats.stage_pass["leverage"] == 0
    assert stats.stage_fail["leverage"] == 0
    assert stats.stage_not_applied["interest_coverage"] == 2


def test_survivors_requires_passing_every_applied_gate():
    outcomes = [
        _outcome("A", gm=True, pe=True, fcf=True),
        _outcome("A2", gm=True, pe=True, fcf=False),
    ]
    stats = compute_funnel(outcomes)
    assert stats.survivors == 1


def test_render_funnel_markdown_smoke():
    from src.screen.funnel import render_funnel_markdown
    outcomes = [_outcome("A")]
    stats = compute_funnel(outcomes)
    md = render_funnel_markdown(stats)
    assert "Screen funnel" in md
    assert "Survivors" in md
