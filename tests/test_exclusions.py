"""Tests for the config-driven exclusion engine (src.universe.exclusions).

These tests pin the exact values in the WP-2/WP-2b spec: SIC boundaries
(6499 vs 6500), exclusion ordering (first rule that fires wins), ADR flag
logic (20-F/40-F form-history path — now the SOLE mechanism as of WP-2b,
FMP's isAdr flag is gone), filer-history operating-company check (WP-2b,
replaces FMP isEtf/isFund flags), cap-band edges at exactly $100M/$500M,
and missing-SIC/missing-filing-history data-quality surfacing (never
silently kept or dropped). Config values are pulled from the real
config/thresholds.yaml (via src.config.load_thresholds) wherever the test
is exercising real D-register behavior, and an explicit local config dict
only where a test needs to isolate one exclusion toggle from another.
"""

from __future__ import annotations

import pytest

from src.config import load_thresholds
from src.universe.exclusions import (
    FILER_HISTORY_LOOKBACK_MONTHS,
    UniverseRow,
    is_non_common_by_heuristic,
    run_exclusions,
    run_market_cap_exclusion,
    run_pre_market_exclusions,
)

AS_OF = "2026-07-08"


def make_row(
    ticker="TEST",
    cik="0000000001",
    name="Test Co",
    exchange="NASDAQ",
    sic="7372",  # prepackaged software: not in any excluded SIC range
    market_cap=250_000_000,
    has_recent_operating_filing=True,  # default: survives filer_type stage
    **kwargs,
) -> UniverseRow:
    return UniverseRow(
        ticker=ticker,
        cik=cik,
        name=name,
        exchange=exchange,
        sic=sic,
        market_cap=market_cap,
        as_of=AS_OF,
        has_recent_operating_filing=has_recent_operating_filing,
        **kwargs,
    )


@pytest.fixture
def full_config():
    return load_thresholds()


# --- SIC classification boundaries ------------------------------------------


def test_sic_6499_is_financials_excluded(full_config):
    row = make_row(sic="6499")
    run_exclusions([row], full_config)
    assert row.excluded is True
    assert row.exclusion_stage == "financials"


def test_sic_6500_is_not_financials_but_is_reit(full_config):
    row = make_row(sic="6500")
    run_exclusions([row], full_config)
    assert row.excluded is True
    # 6500 must NOT be caught by the financials stage (6000-6499) — it should
    # fall through to reits_bdcs (6500-6599), proving the boundary is exact.
    assert row.exclusion_stage == "reits_bdcs"


def test_sic_6000_is_financials_lower_bound(full_config):
    row = make_row(sic="6000")
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "financials"


def test_sic_5999_is_not_financials(full_config):
    row = make_row(sic="5999")
    run_exclusions([row], full_config)
    assert row.excluded is False


def test_sic_6599_is_reit_upper_bound(full_config):
    row = make_row(sic="6599")
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "reits_bdcs"


def test_sic_6600_is_not_reit_range(full_config):
    row = make_row(sic="6600")
    run_exclusions([row], full_config)
    assert row.excluded is False


def test_sic_6798_explicit_reit_code(full_config):
    row = make_row(sic="6798")
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "reits_bdcs"


def test_sic_6726_bdc_investment_office(full_config):
    row = make_row(sic="6726")
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "reits_bdcs"


def test_sic_6770_spac_shell(full_config):
    row = make_row(sic="6770")
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "spacs_shells"


# --- Exclusion ordering: first rule that fires wins -------------------------


def test_exchange_exclusion_fires_before_sic_exclusion(full_config):
    # OTC exchange AND a financials SIC: exchange stage runs first, so the
    # recorded reason must be "exchange", never "financials".
    row = make_row(exchange="OTC", sic="6022")
    run_exclusions([row], full_config)
    assert row.excluded is True
    assert row.exclusion_stage == "exchange"


def test_financials_fires_before_market_cap(full_config):
    # A bank-SIC row that's also outside the cap band: financials (stage 2)
    # must be recorded, not market_cap (stage 7) — first rule wins.
    row = make_row(sic="6022", market_cap=50_000_000)
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "financials"


def test_reits_bdcs_fires_before_adrs_fpis(full_config):
    row = make_row(sic="6798", files_20f_or_40f=True)
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "reits_bdcs"


def test_spacs_shells_fires_before_market_cap(full_config):
    row = make_row(sic="6770", market_cap=10_000_000_000)
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "spacs_shells"


def test_adrs_fpis_fires_before_filer_type(full_config):
    # Both the ADR/FPI signal and the filer-type signal would fire; ADR/FPI
    # (stage 5) runs before filer_type (stage 6), so that's the recorded reason.
    row = make_row(files_20f_or_40f=True, has_recent_operating_filing=False)
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "adrs_fpis"


def test_filer_type_fires_before_market_cap(full_config):
    row = make_row(has_recent_operating_filing=False, market_cap=50_000_000)
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "filer_type"


def test_already_excluded_row_not_overwritten_by_later_stage(full_config):
    row = make_row(exchange="OTC")
    row.exclude("exchange", "manually pre-excluded for this test")
    run_exclusions([row], full_config)
    assert row.exclusion_reason == "manually pre-excluded for this test"


# --- ADR / FPI: sole mechanism is 20-F/40-F filing history (WP-2b) ----------


def test_20f_form_history_excludes(full_config):
    row = make_row(files_20f_or_40f=True)
    run_exclusions([row], full_config)
    assert row.excluded is True
    assert row.exclusion_stage == "adrs_fpis"
    assert "20-F/40-F" in row.exclusion_reason


def test_no_20f_form_history_survives_adr_stage(full_config):
    row = make_row(files_20f_or_40f=False)
    run_exclusions([row], full_config)
    assert row.exclusion_stage != "adrs_fpis"


def test_adrs_fpis_exclusion_respects_config_flag_off():
    row = make_row(files_20f_or_40f=True)
    config = load_thresholds()
    config = {**config, "exclusions": {**config["exclusions"], "adrs_fpis": False}}
    run_exclusions([row], config)
    assert row.exclusion_stage != "adrs_fpis"


# --- Filer-type: non-operating-company exclusion (WP-2b, replaces FMP flags) --


def test_no_recent_operating_filing_excludes_at_filer_type_stage(full_config):
    row = make_row(has_recent_operating_filing=False)
    run_exclusions([row], full_config)
    assert row.excluded is True
    assert row.exclusion_stage == "filer_type"
    assert str(FILER_HISTORY_LOOKBACK_MONTHS) in row.exclusion_reason


def test_recent_operating_filing_survives_filer_type_stage(full_config):
    row = make_row(has_recent_operating_filing=True)
    run_exclusions([row], full_config)
    assert row.exclusion_stage != "filer_type"


def test_filer_type_none_not_excluded_but_surfaced(full_config):
    row = make_row(has_recent_operating_filing=None)
    result = run_exclusions([row], full_config)
    assert row.exclusion_stage != "filer_type"
    assert row.excluded is False
    assert any("filer-history" in note and row.ticker in note for note in result.data_quality_notes)


def test_filer_type_respects_config_flag_off():
    row = make_row(has_recent_operating_filing=False)
    config = load_thresholds()
    config = {**config, "exclusions": {**config["exclusions"], "filer_type_operating_company": False}}
    run_exclusions([row], config)
    assert row.exclusion_stage != "filer_type"
    assert row.excluded is False


def test_filer_type_lookback_constant_is_18_months():
    # Pins the hardcoded (not config-dial) lookback window per WP-2b spec.
    assert FILER_HISTORY_LOOKBACK_MONTHS == 18


# --- Market-cap band edges ---------------------------------------------------


def test_market_cap_exactly_floor_is_included(full_config):
    row = make_row(market_cap=100_000_000.0)
    run_exclusions([row], full_config)
    assert row.excluded is False


def test_market_cap_exactly_ceiling_is_included(full_config):
    row = make_row(market_cap=500_000_000.0)
    run_exclusions([row], full_config)
    assert row.excluded is False


def test_market_cap_just_below_floor_excluded(full_config):
    row = make_row(market_cap=99_999_999.99)
    run_exclusions([row], full_config)
    assert row.excluded is True
    assert row.exclusion_stage == "market_cap"


def test_market_cap_just_above_ceiling_excluded(full_config):
    row = make_row(market_cap=500_000_000.01)
    run_exclusions([row], full_config)
    assert row.excluded is True
    assert row.exclusion_stage == "market_cap"


def test_market_cap_missing_not_excluded_but_surfaced(full_config):
    row = make_row(market_cap=None)
    result = run_exclusions([row], full_config)
    assert row.excluded is False
    assert any("market_cap" in note for note in result.data_quality_notes)


# --- Missing-SIC handling: surfaced, never silently kept or dropped --------


def test_unknown_sic_not_excluded_on_sic_stages(full_config):
    row = make_row(sic=None)
    result = run_exclusions([row], full_config)
    # Not excluded purely because SIC is unknown (never silently drop).
    assert row.exclusion_stage != "financials"
    assert row.exclusion_stage != "reits_bdcs"
    assert row.exclusion_stage != "spacs_shells"


def test_unknown_sic_flagged_and_surfaced_in_data_quality(full_config):
    row = make_row(sic=None)
    result = run_exclusions([row], full_config)
    assert row.sic_unknown is True
    assert any(row.ticker in note for note in result.data_quality_notes)
    assert any("SIC unknown" in n for n in row.notes)


def test_malformed_sic_string_treated_as_unknown(full_config):
    row = make_row(sic="not-a-sic")
    result = run_exclusions([row], full_config)
    assert row.sic_unknown is True


# --- CIK join integrity (row identity survives the pipeline) ---------------


def test_all_input_rows_present_in_output(full_config):
    rows = [make_row(ticker=f"T{i}", cik=f"{i:010d}") for i in range(5)]
    result = run_exclusions(rows, full_config)
    assert len(result.rows) == 5
    assert {r.ticker for r in result.rows} == {f"T{i}" for i in range(5)}


def test_surviving_returns_only_non_excluded():
    config = load_thresholds()
    survivor = make_row(ticker="SURVIVOR", sic="7372", market_cap=250_000_000)
    excluded = make_row(ticker="EXCLUDED", sic="6022")
    result = run_exclusions([survivor, excluded], config)
    survivors = result.surviving()
    assert len(survivors) == 1
    assert survivors[0].ticker == "SURVIVOR"


# --- Exchange-stage: common-stock-only heuristics ---------------------------


def test_non_nyse_nasdaq_exchange_excluded(full_config):
    row = make_row(exchange="OTC Markets")
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "exchange"


@pytest.mark.parametrize(
    "ticker,name,expected_kind",
    [
        ("ABC.WS", None, "warrant"),
        ("ABC-WS", None, "warrant"),
        ("ABC", "Widgets Inc Warrants", "warrant"),
        ("ABC.U", None, "unit"),
        ("ABC-U", None, "unit"),
        ("ABC", "Widgets Acquisition Units", "unit"),
        ("ABC-PRA", None, "preferred"),
        ("ABC.PR", None, "preferred"),
        ("ABC", "Widgets Inc 6.5% Preferred", "preferred"),
    ],
)
def test_ticker_class_heuristic_detects_non_common(ticker, name, expected_kind):
    reason = is_non_common_by_heuristic(ticker, name)
    assert reason is not None
    assert expected_kind in reason


@pytest.mark.parametrize("ticker", ["UUUU", "ABCU", "TRUE", "PRGS", "AWS", "ABCWS"])
def test_ticker_class_heuristic_does_not_false_positive_on_plain_tickers(ticker):
    # These end in letters used by the heuristic suffixes but WITHOUT the
    # required delimiter, so must NOT be flagged — guards against the
    # heuristic being too aggressive and excluding real common stock.
    assert is_non_common_by_heuristic(ticker, "Some Normal Company") is None


def test_non_common_heuristic_excludes_at_exchange_stage(full_config):
    row = make_row(ticker="ABC.WS", name="Widgets Inc")
    run_exclusions([row], full_config)
    assert row.exclusion_stage == "exchange"
    assert "warrant" in row.exclusion_reason


# --- Funnel accounting -------------------------------------------------------


def test_funnel_counts_sum_correctly(full_config):
    rows = [
        make_row(ticker="SURVIVE", sic="7372", market_cap=250_000_000),
        make_row(ticker="BANK", sic="6022"),
        make_row(ticker="OTCNAME", exchange="OTC"),
    ]
    result = run_exclusions(rows, full_config)
    total_excluded_across_stages = sum(s.excluded_this_stage for s in result.funnel)
    assert total_excluded_across_stages == 2
    final_stage = result.funnel[-1]
    assert final_stage.remaining_after_stage == 1


def test_funnel_starting_stage_records_full_count(full_config):
    rows = [make_row(ticker=f"T{i}") for i in range(3)]
    result = run_exclusions(rows, full_config)
    assert result.funnel[0].stage == "starting_universe"
    assert result.funnel[0].remaining_after_stage == 3


def test_funnel_includes_all_seven_stages(full_config):
    row = make_row()
    result = run_exclusions([row], full_config)
    stage_names = [s.stage for s in result.funnel]
    assert stage_names == [
        "starting_universe",
        "exchange",
        "financials",
        "reits_bdcs",
        "spacs_shells",
        "adrs_fpis",
        "filer_type",
        "market_cap",
    ]


# --- Two-phase split: run_pre_market_exclusions + run_market_cap_exclusion --
# (WP-2b: build.py uses these directly instead of run_exclusions(), so
# shares/price are only fetched for pre-market survivors. run_exclusions()
# is a convenience wrapper still used by most tests above.)


def test_pre_market_exclusions_does_not_touch_market_cap_stage(full_config):
    # A row that's out-of-band on market_cap but otherwise clean should NOT
    # be excluded by run_pre_market_exclusions() alone — that's stage 7,
    # deliberately deferred.
    row = make_row(market_cap=50_000_000)  # out of band, but pre-market stages don't check this
    result = run_pre_market_exclusions([row], full_config)
    assert row.excluded is False
    assert all(s.stage != "market_cap" for s in result.funnel)


def test_market_cap_exclusion_runs_only_stage_seven(full_config):
    row = make_row(market_cap=50_000_000)
    result = run_market_cap_exclusion([row], full_config)
    assert row.excluded is True
    assert row.exclusion_stage == "market_cap"
    assert [s.stage for s in result.funnel] == ["market_cap"]


def test_market_cap_exclusion_chains_onto_starting_funnel(full_config):
    row = make_row(market_cap=250_000_000)
    pre = run_pre_market_exclusions([row], full_config)
    post = run_market_cap_exclusion([row], full_config, starting_funnel=pre.funnel)
    stage_names = [s.stage for s in post.funnel]
    assert stage_names[:-1] == [s.stage for s in pre.funnel]
    assert stage_names[-1] == "market_cap"


def test_two_phase_split_produces_same_result_as_run_exclusions(full_config):
    row_a = make_row(ticker="A", sic="7372", market_cap=250_000_000)
    row_b = make_row(ticker="B", sic="6022", market_cap=250_000_000)

    combined_rows = [make_row(ticker="A", sic="7372", market_cap=250_000_000), make_row(ticker="B", sic="6022", market_cap=250_000_000)]
    combined_result = run_exclusions(combined_rows, full_config)

    split_rows = [row_a, row_b]
    pre = run_pre_market_exclusions(split_rows, full_config)
    post = run_market_cap_exclusion(split_rows, full_config, starting_funnel=pre.funnel)

    combined_by_ticker = {r.ticker: r for r in combined_result.rows}
    split_by_ticker = {r.ticker: r for r in post.rows}
    for ticker in ("A", "B"):
        assert combined_by_ticker[ticker].excluded == split_by_ticker[ticker].excluded
        assert combined_by_ticker[ticker].exclusion_stage == split_by_ticker[ticker].exclusion_stage
