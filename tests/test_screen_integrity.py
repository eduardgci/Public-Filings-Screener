"""Integrity-flag tests (known false-positive categories).

SYNTHETIC inputs only. These assert the *detection* logic — that a known
artifact shape raises the right flag, and that a clean name raises none.
They deliberately also assert the non-behavior that matters most: flagging
never removes a name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from src.screen import integrity as I


# --- minimal stand-ins for the real objects --------------------------------

@dataclass
class _M:
    value: Optional[float]

    @property
    def ok(self) -> bool:
        return self.value is not None


@dataclass
class _MS:
    metrics: dict


@dataclass
class _R:
    value: Optional[float]

    @property
    def ok(self) -> bool:
        return self.value is not None


@dataclass
class _B:
    net_income: _R
    pretax_income: _R
    equity: _R
    revenue: _R


def _bundle(ni=10.0, pretax=20.0, equity=100.0, revenue=50_000_000.0):
    return _B(_R(ni), _R(pretax), _R(equity), _R(revenue))


def _metrics(**kw):
    return _MS({k: _M(v) for k, v in kw.items()})


# --- ratio bounds ----------------------------------------------------------

def test_gross_margin_above_100pct_is_flagged():
    r = I.check_metrics(_metrics(gross_margin_ttm=1.4))
    assert "implausible_gm" in r.flags


def test_gross_margin_below_negative_100pct_is_flagged():
    r = I.check_metrics(_metrics(gross_margin_ttm=-2.5))
    assert "implausible_gm" in r.flags


def test_ordinary_gross_margin_is_not_flagged():
    for gm in (0.05, 0.25, 0.62, 0.99, -0.3):
        assert I.check_metrics(_metrics(gross_margin_ttm=gm)).clean, gm


def test_gross_margin_at_exact_bounds_is_not_flagged():
    """Boundaries are inclusive: exactly 100% GM is degenerate but not
    arithmetically impossible (zero cost of revenue)."""
    assert I.check_metrics(_metrics(gross_margin_ttm=1.0)).clean
    assert I.check_metrics(_metrics(gross_margin_ttm=-1.0)).clean


def test_single_digit_pe_below_floor_is_flagged():
    r = I.check_metrics(_metrics(trailing_pe_mcap=1.2))
    assert "implausible_pe" in r.flags


def test_negative_pe_is_not_flagged_by_the_low_pe_rule():
    """Negative P/E means negative earnings — already handled by the D6
    negative-EPS policy, and not the 'suspiciously cheap' shape this rule
    is looking for."""
    assert I.check_metrics(_metrics(trailing_pe_mcap=-8.0)).clean


def test_normal_pe_is_not_flagged():
    for pe in (3.0, 12.0, 24.9):
        assert I.check_metrics(_metrics(trailing_pe_mcap=pe)).clean, pe


def test_unresolved_metrics_produce_no_flags():
    assert I.check_metrics(_metrics(gross_margin_ttm=None, trailing_pe_mcap=None)).clean
    assert I.check_metrics(None).clean


# --- statement-level checks ------------------------------------------------

def test_net_income_above_pretax_flags_tax_benefit():
    r = I.check_bundle(_bundle(ni=50.0, pretax=10.0))
    assert "tax_benefit_earnings" in r.flags


def test_normal_tax_expense_is_not_flagged():
    assert "tax_benefit_earnings" not in I.check_bundle(_bundle(ni=10.0, pretax=20.0)).flags


def test_negative_equity_is_flagged():
    assert "negative_equity" in I.check_bundle(_bundle(equity=-5_000_000.0)).flags


def test_thin_revenue_is_flagged():
    assert "thin_revenue" in I.check_bundle(_bundle(revenue=0.0)).flags


def test_ordinary_revenue_is_not_flagged():
    assert "thin_revenue" not in I.check_bundle(_bundle(revenue=250_000_000.0)).flags


def test_missing_bundle_produces_no_flags():
    assert I.check_bundle(None).clean


# --- dual class ------------------------------------------------------------

def test_multi_class_row_is_flagged():
    assert "dual_class_mcap" in I.check_multi_class({"is_multi_class_shares": "True"}).flags


def test_single_class_row_is_not_flagged():
    assert I.check_multi_class({"is_multi_class_shares": "False"}).clean
    assert I.check_multi_class({}).clean
    assert I.check_multi_class(None).clean


# --- pending M&A -----------------------------------------------------------

def test_merger_forms_are_flagged():
    for form in ("S-4", "DEFM14A", "PREM14A"):
        assert "pending_ma" in I.check_merger_history(["10-K", form]).flags, form


def test_ordinary_filing_history_is_not_flagged():
    assert I.check_merger_history(["10-K", "10-Q", "8-K", "DEF 14A"]).clean


def test_empty_filing_history_is_not_flagged():
    assert I.check_merger_history([]).clean
    assert I.check_merger_history(None).clean


# --- aggregation -----------------------------------------------------------

def test_evaluate_merges_every_source():
    r = I.evaluate(
        metric_set=_metrics(gross_margin_ttm=1.5, trailing_pe_mcap=0.5),
        bundle=_bundle(ni=99.0, pretax=1.0, equity=-1.0, revenue=0.0),
        universe_row={"is_multi_class_shares": "true"},
        recent_forms=["S-4"],
        non_statement_forms={"DEF 14A": 2},
    )
    for expected in ("implausible_gm", "implausible_pe", "tax_benefit_earnings",
                     "negative_equity", "thin_revenue", "dual_class_mcap",
                     "pending_ma", "proxy_data_present"):
        assert expected in r.flags, expected


def test_evaluate_on_a_clean_name_yields_nothing():
    r = I.evaluate(
        metric_set=_metrics(gross_margin_ttm=0.42, trailing_pe_mcap=14.0),
        bundle=_bundle(),
        universe_row={"is_multi_class_shares": "False"},
        recent_forms=["10-K", "10-Q"],
        non_statement_forms={},
    )
    assert r.clean
    assert r.as_columns() == {"integrity_flags": "", "integrity_notes": ""}


def test_evaluate_with_no_inputs_does_not_raise():
    assert I.evaluate().clean


def test_flags_are_deduplicated():
    r = I.IntegrityResult()
    r.add("implausible_pe", "first")
    r.add("implausible_pe", "second")
    assert r.flags == ["implausible_pe"]


def test_as_columns_is_pipe_delimited():
    r = I.evaluate(metric_set=_metrics(gross_margin_ttm=2.0, trailing_pe_mcap=0.1))
    cols = r.as_columns()
    assert cols["integrity_flags"] == "implausible_gm|implausible_pe"


def test_every_flag_has_a_reader_facing_description():
    """A flag with no explanation is worse than no flag — the reader can't
    act on it."""
    emitted = I.evaluate(
        metric_set=_metrics(gross_margin_ttm=1.5, trailing_pe_mcap=0.5),
        bundle=_bundle(ni=99.0, pretax=1.0, equity=-1.0, revenue=0.0),
        universe_row={"is_multi_class_shares": "true"},
        recent_forms=["S-4"],
        non_statement_forms={"DEF 14A": 1},
    ).flags
    for f in emitted:
        assert f in I.FLAG_DESCRIPTIONS, f
    assert len(I.describe(emitted)) == len(emitted)


# --- real object shapes ----------------------------------------------------
# Regression: the bundle mixes TTMResult (flows, has `.ok`) with InstantValue
# (balance-sheet items, which do NOT). An earlier revision read `.ok`
# unconditionally and raised AttributeError on every real row.

def test_check_bundle_accepts_real_ttm_and_instant_objects():
    from datetime import date as _date

    from src.fundamentals import ttm as T

    bundle = type("B", (), {})()
    bundle.net_income = T.TTMResult(concept="NetIncomeLoss", unit="USD", value=50.0,
                                    method="quarter_sum", period_end=_date(2025, 12, 31))
    bundle.pretax_income = T.TTMResult(concept="IncomeLossFromContinuingOperations",
                                       unit="USD", value=10.0, method="quarter_sum",
                                       period_end=_date(2025, 12, 31))
    bundle.equity = T.InstantValue(concept="StockholdersEquity", unit="USD",
                                   value=-1_000.0, period_end=_date(2025, 12, 31))
    bundle.revenue = T.TTMResult(concept="Revenues", unit="USD", value=0.0,
                                 method="quarter_sum", period_end=_date(2025, 12, 31))

    r = I.check_bundle(bundle)
    assert "tax_benefit_earnings" in r.flags
    assert "negative_equity" in r.flags
    assert "thin_revenue" in r.flags


def test_check_bundle_tolerates_unresolved_instant():
    from src.fundamentals import ttm as T

    bundle = type("B", (), {})()
    bundle.net_income = T.TTMResult(None, None, None, None, None)
    bundle.pretax_income = T.TTMResult(None, None, None, None, None)
    bundle.equity = T.InstantValue(None, None, None, None)
    bundle.revenue = T.TTMResult(None, None, None, None, None)
    assert I.check_bundle(bundle).clean
