"""TTM stitching engine tests (WP-3 item 4). All fixtures SYNTHETIC — see
tests/fixtures_ttm.py banner. These test mechanics, never reconciliation."""

from __future__ import annotations

from datetime import date

import pytest

from src.fundamentals import ttm as T
from tests import fixtures_ttm as F


def _stitch(concept_block, concept="Revenues", unit="USD"):
    cf = F.companyfacts(concepts_usgaap={concept: concept_block})
    return T.stitch_ttm_multi(cf, [concept], unit)


# --- basic quarter-sum ------------------------------------------------------

def test_four_discrete_quarters_sum_to_ttm():
    res = _stitch(F.four_discrete_quarters(vals=(100, 110, 120, 130)))
    assert res.ok
    assert res.value == 460
    assert res.method == "quarter_sum"
    assert res.period_end == date(2025, 12, 31)
    assert len(res.quarters) == 4


def test_ytd_ladder_differenced_into_quarters():
    res = _stitch(F.ytd_ladder(quarters=(100, 110, 120, 130)))
    assert res.ok
    assert res.value == pytest.approx(460)
    # every quarter should be recoverable via ytd_diff (no direct quarter facts)
    assert all(q.derivation in ("ytd_diff", "direct") for q in res.quarters)
    assert res.period_end == date(2025, 12, 31)


def test_q4_derived_as_annual_minus_nine_months():
    # discrete Q1-Q3 + only the ANNUAL (no discrete Q4): Q4 = FY - 9mo
    q = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1"),
        F.fact("2025-04-01", "2025-06-30", 110, "a", "2026-02-01", "Q2"),
        F.fact("2025-07-01", "2025-09-30", 120, "a", "2026-02-01", "Q3"),
        F.fact("2025-01-01", "2025-09-30", 330, "a", "2026-02-01", "Q3"),  # 9mo YTD
        F.fact("2025-01-01", "2025-12-31", 460, "a", "2026-02-01", "FY", "10-K"),  # annual
    ]
    res = _stitch(F.usd_concept(q))
    assert res.ok
    assert res.value == pytest.approx(460)
    assert res.period_end == date(2025, 12, 31)


# --- restatement preference -------------------------------------------------

def test_restatement_prefers_latest_filed_and_records_superseded():
    # same Q3 period filed twice: original 120, restated 125 (filed later)
    q = [
        F.fact("2025-01-01", "2025-03-31", 100, "a1", "2025-05-01", "Q1"),
        F.fact("2025-04-01", "2025-06-30", 110, "a2", "2025-08-01", "Q2"),
        F.fact("2025-07-01", "2025-09-30", 120, "a3", "2025-11-01", "Q3"),
        F.fact("2025-07-01", "2025-09-30", 125, "a4", "2026-02-15", "FY"),  # restated, later filed
        F.fact("2025-10-01", "2025-12-31", 130, "a4", "2026-02-15", "FY", "10-K"),
    ]
    res = _stitch(F.usd_concept(q))
    assert res.ok
    # trailing 4 quarters use restated Q3=125 -> 100+110+125+130 = 465
    assert res.value == pytest.approx(465)
    assert any(r.kept_val == 125 and r.superseded_val == 120 for r in res.restatements)


def test_duplicate_tag_same_accession_is_surfaced_not_averaged():
    # two different values for the SAME (start,end) in the SAME accession
    q = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1"),
        F.fact("2025-04-01", "2025-06-30", 110, "a", "2026-02-01", "Q2"),
        F.fact("2025-07-01", "2025-09-30", 120, "a", "2026-02-01", "Q3"),
        F.fact("2025-10-01", "2025-12-31", 130, "a", "2026-02-01", "Q4"),
        F.fact("2025-10-01", "2025-12-31", 999, "a", "2026-02-01", "Q4"),  # duplicate conflict
    ]
    res = _stitch(F.usd_concept(q))
    # the conflicted Q4 is unresolved -> not tiled; duplicate surfaced
    assert any(d.end == date(2025, 12, 31) and 130 in d.values and 999 in d.values
               for d in res.duplicates)
    # no averaging: 564.5 (=(130+999)/2) must never appear
    assert res.value != pytest.approx((130 + 999) / 2)


# --- missing quarter --------------------------------------------------------

def test_missing_quarter_no_annual_yields_ttm_gap_none():
    # only 3 quarters, no annual/ytd anchor -> cannot form TTM, reason recorded
    q = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1"),
        F.fact("2025-04-01", "2025-06-30", 110, "a", "2026-02-01", "Q2"),
        # Q3 missing
        F.fact("2025-10-01", "2025-12-31", 130, "a", "2026-02-01", "Q4"),
    ]
    res = _stitch(F.usd_concept(q))
    assert not res.ok
    assert res.value is None
    assert "ttm_gap" in res.note or "annual" in res.note


def test_missing_quarter_with_annual_uses_annual_plus_ytd():
    # Q4 discrete missing, but 9mo YTD + annual present -> annual+ytd fallback path
    q = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1"),
        F.fact("2025-04-01", "2025-06-30", 110, "a", "2026-02-01", "Q2"),
        # discrete Q3 & Q4 both absent; supply 9mo YTD and annual for prior/curr FY
        F.fact("2024-01-01", "2024-12-31", 400, "a0", "2025-02-01", "FY", "10-K"),
        F.fact("2024-01-01", "2024-09-30", 300, "a0", "2024-11-01", "Q3"),
        F.fact("2025-01-01", "2025-09-30", 330, "a", "2025-11-01", "Q3"),
    ]
    res = _stitch(F.usd_concept(q))
    assert res.ok
    # TTM = last_annual(400) + newest_ytd(330) - prior_year_ytd(300) = 430
    assert res.value == pytest.approx(430)
    assert res.method == "annual_plus_ytd"


# --- fiscal-year change / 52-53 week ---------------------------------------

def test_fiscal_year_change_shifted_end_still_tiles():
    # quarters whose ends drift (fiscal calendar), spans 90-98d, must still tile
    q = [
        F.fact("2025-02-02", "2025-05-03", 100, "a", "2026-06-01", "Q1"),  # 90d
        F.fact("2025-05-04", "2025-08-02", 110, "a", "2026-06-01", "Q2"),  # 90d
        F.fact("2025-08-03", "2025-11-01", 120, "a", "2026-06-01", "Q3"),  # 90d
        F.fact("2025-11-02", "2026-01-31", 130, "a", "2026-06-01", "Q4"),  # 90d (53-wk drift)
    ]
    res = _stitch(F.usd_concept(q))
    assert res.ok
    assert res.value == pytest.approx(460)
    assert res.period_end == date(2026, 1, 31)


def test_stub_transition_period_is_surfaced_not_summed():
    # a 50-day stub period (fiscal-year change transition) must NOT be tiled
    q = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1"),
        F.fact("2025-04-01", "2025-06-30", 110, "a", "2026-02-01", "Q2"),
        F.fact("2025-07-01", "2025-09-30", 120, "a", "2026-02-01", "Q3"),
        F.fact("2025-10-01", "2025-12-31", 130, "a", "2026-02-01", "Q4"),
        F.fact("2026-01-01", "2026-02-20", 40, "a", "2026-03-01", "TR"),  # 50d stub
    ]
    kept, _, _ = T.dedup_prefer_latest_filed(
        T.extract_facts(F.companyfacts(concepts_usgaap={"Revenues": F.usd_concept(q)}), "Revenues"))
    quarters, notes = T.derive_quarters(kept)
    assert any("non-standard period span" in n for n in notes)
    # the stub end is not a tiled quarter
    assert date(2026, 2, 20) not in quarters


# --- prior-year TTM (revenue_growth_ttm_yoy support, 2026-07-20) ------------

def _two_years_discrete_quarters(concept="Revenues", vals_2024=(80, 90, 100, 110),
                                 vals_2025=(100, 110, 120, 130), accn="a", filed="2026-02-01"):
    q = [
        F.fact("2024-01-01", "2024-03-31", vals_2024[0], accn, filed, "Q1"),
        F.fact("2024-04-01", "2024-06-30", vals_2024[1], accn, filed, "Q2"),
        F.fact("2024-07-01", "2024-09-30", vals_2024[2], accn, filed, "Q3"),
        F.fact("2024-10-01", "2024-12-31", vals_2024[3], accn, filed, "Q4"),
        F.fact("2025-01-01", "2025-03-31", vals_2025[0], accn, filed, "Q1"),
        F.fact("2025-04-01", "2025-06-30", vals_2025[1], accn, filed, "Q2"),
        F.fact("2025-07-01", "2025-09-30", vals_2025[2], accn, filed, "Q3"),
        F.fact("2025-10-01", "2025-12-31", vals_2025[3], accn, filed, "Q4"),
    ]
    return F.companyfacts(concepts_usgaap={concept: F.usd_concept(q)})


def test_prior_year_ttm_tiles_from_quarters_a_year_back():
    cf = _two_years_discrete_quarters()
    current = T.stitch_ttm_multi(cf, ["Revenues"], "USD")
    assert current.ok and current.value == 460 and current.period_end == date(2025, 12, 31)
    prior = T.stitch_ttm_prior_year_multi(cf, ["Revenues"], "USD", anchor_end=current.period_end)
    assert prior.ok
    assert prior.value == pytest.approx(380)  # 80+90+100+110
    assert prior.period_end == date(2024, 12, 31)
    assert prior.method == "quarter_sum_prior_year"


def test_prior_year_ttm_undefined_when_no_data_that_far_back():
    # only 2025 quarters exist -> nothing to tile ~365d before 2025-12-31
    cf = F.companyfacts(concepts_usgaap={"Revenues": F.four_discrete_quarters(
        vals=(100, 110, 120, 130))})
    current = T.stitch_ttm_multi(cf, ["Revenues"], "USD")
    assert current.ok
    prior = T.stitch_ttm_prior_year_multi(cf, ["Revenues"], "USD", anchor_end=current.period_end)
    assert not prior.ok
    assert "could not tile" in prior.note or "no candidate concept" in prior.note


def test_prior_year_ttm_undefined_without_anchor():
    cf = _two_years_discrete_quarters()
    prior = T.stitch_ttm_prior_year_multi(cf, ["Revenues"], "USD", anchor_end=None)
    assert not prior.ok
    assert "no anchor" in prior.note


# --- concept freshness ------------------------------------------------------

def test_freshest_concept_selected_over_stale_synonym():
    # stale 'Revenues' (2019) vs fresh 'RevenueFromContractWithCustomer...' (2025)
    stale = F.four_discrete_quarters(vals=(50, 50, 50, 50))
    # relabel stale to 2019 ends
    stale_2019 = F.usd_concept([
        F.fact("2019-01-01", "2019-03-31", 50, "old", "2019-05-01", "Q1"),
        F.fact("2019-04-01", "2019-06-30", 50, "old", "2019-08-01", "Q2"),
        F.fact("2019-07-01", "2019-09-30", 50, "old", "2019-11-01", "Q3"),
        F.fact("2019-10-01", "2019-12-31", 50, "old", "2020-02-01", "Q4"),
    ])
    fresh = F.four_discrete_quarters(vals=(100, 110, 120, 130))
    cf = F.companyfacts(concepts_usgaap={
        "Revenues": stale_2019,
        "RevenueFromContractWithCustomerExcludingAssessedTax": fresh,
    })
    res = T.stitch_ttm_multi(cf, ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"], "USD")
    assert res.period_end == date(2025, 12, 31)
    assert res.concept == "RevenueFromContractWithCustomerExcludingAssessedTax"
    assert res.value == pytest.approx(460)


# --- instant + history + shares --------------------------------------------

def test_latest_instant_picks_most_recent_period():
    c = F.usd_concept([
        F.instant_fact("2025-09-30", 500, "a", "2025-11-01"),
        F.instant_fact("2025-12-31", 550, "a", "2026-02-01"),
    ])
    cf = F.companyfacts(concepts_usgaap={"CashAndCashEquivalentsAtCarryingValue": c})
    iv = T.latest_instant(cf, ["CashAndCashEquivalentsAtCarryingValue"], "USD")
    assert iv.value == 550
    assert iv.period_end == date(2025, 12, 31)


def test_dei_multi_class_shares_summed_and_flagged():
    dei = {"EntityCommonStockSharesOutstanding": F.shares_concept([
        F.instant_fact("2026-04-01", 40_000_000, "acc", "2026-04-10"),  # class A
        F.instant_fact("2026-04-01", 10_000_000, "acc", "2026-04-10"),  # class B, same filing
    ])}
    cf = F.companyfacts(concepts_dei=dei)
    sh = T.extract_shares_outstanding(cf)
    assert sh.shares == 50_000_000
    assert sh.is_multi_class is True
    assert sh.class_count == 2


# --- balance-sheet staleness guard (fix 2, post-reconciliation 2026-07-08,
# HAIN case: LongTermDebtNoncurrent last filed 2023-06-30 vs a 2026-03-31
# 10-Q --> overstated debt/EV unless rejected as stale) ----------------------

def test_latest_instant_rejects_stale_candidate_falls_back_to_fresher_concept():
    # primary concept stale (>550d vs reference); fallback concept fresh.
    stale = F.usd_concept([F.instant_fact("2023-06-30", 821_181_000, "old", "2023-08-24")])
    fresh = F.usd_concept([F.instant_fact("2026-03-31", 312_000, "new", "2026-05-11")])
    cf = F.companyfacts(concepts_usgaap={
        "LongTermDebtNoncurrent": stale,
        "LongTermDebtAndCapitalLeaseObligations": fresh,
    })
    iv = T.latest_instant(cf, ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
                          "USD", stale_reference=date(2026, 3, 31))
    assert iv.value == 312_000
    assert iv.concept == "LongTermDebtAndCapitalLeaseObligations"
    assert iv.stale is False


def test_latest_instant_all_candidates_stale_returns_unknown_flagged():
    stale = F.usd_concept([F.instant_fact("2023-06-30", 821_181_000, "old", "2023-08-24")])
    cf = F.companyfacts(concepts_usgaap={"LongTermDebtNoncurrent": stale})
    iv = T.latest_instant(cf, ["LongTermDebtNoncurrent"], "USD",
                          stale_reference=date(2026, 3, 31))
    assert iv.value is None
    assert iv.stale is True
    assert "stale" in iv.note.lower()
    assert "2023-06-30" in iv.note


def test_latest_instant_within_staleness_window_not_rejected():
    # 400 days old, under the 550-day threshold: should resolve normally.
    c = F.usd_concept([F.instant_fact("2025-02-25", 100, "a", "2025-03-01")])
    cf = F.companyfacts(concepts_usgaap={"LongTermDebtNoncurrent": c})
    iv = T.latest_instant(cf, ["LongTermDebtNoncurrent"], "USD",
                          stale_reference=date(2026, 3, 31))
    assert iv.value == 100
    assert iv.stale is False


def test_latest_instant_no_stale_reference_no_staleness_check():
    # backward-compat: omitting stale_reference performs no staleness check.
    stale = F.usd_concept([F.instant_fact("2019-06-30", 999, "old", "2019-08-24")])
    cf = F.companyfacts(concepts_usgaap={"LongTermDebtNoncurrent": stale})
    iv = T.latest_instant(cf, ["LongTermDebtNoncurrent"], "USD")
    assert iv.value == 999
    assert iv.stale is False


# --- "ever filed" check (fix 4 / A-DEBT2, DEMO case) -------------------------

def test_any_instant_ever_filed_true_when_present_anywhere():
    c = F.usd_concept([F.instant_fact("2019-06-30", 500, "a", "2019-08-24")])
    cf = F.companyfacts(concepts_usgaap={"LongTermDebtNoncurrent": c})
    assert T.any_instant_ever_filed(cf, ["LongTermDebtNoncurrent", "LongTermDebtCurrent"], "USD") is True


def test_any_instant_ever_filed_false_when_absent_from_history():
    cf = F.companyfacts(concepts_usgaap={"Depreciation": F.usd_concept(
        [F.instant_fact("2025-06-30", 1, "a", "2025-08-01")])})
    assert T.any_instant_ever_filed(
        cf, ["LongTermDebtNoncurrent", "LongTermDebtCurrent", "ShortTermBorrowings", "DebtCurrent",
             "LongTermDebt", "DebtLongtermAndShorttermCombinedAmount"], "USD") is False


def test_any_instant_ever_filed_ignores_as_of_and_staleness_by_design():
    # even a very old fact counts as "ever filed" -- distinguishes A-DEBT2
    # (fix 4, genuinely never filed) from staleness (fix 2, filed but old).
    old = F.usd_concept([F.instant_fact("2015-01-01", 5, "a", "2015-02-01")])
    cf = F.companyfacts(concepts_usgaap={"LongTermDebtNoncurrent": old})
    assert T.any_instant_ever_filed(cf, ["LongTermDebtNoncurrent"], "USD") is True


def test_dei_absent_returns_none_with_note():
    cf = F.companyfacts(concepts_usgaap={"Revenues": F.four_discrete_quarters()})
    sh = T.extract_shares_outstanding(cf)
    assert sh.shares is None
    assert "absent" in (sh.note or "")


def test_annual_history_returns_up_to_five_years_freshest_concept():
    facts = [
        F.fact(f"{y}-01-01", f"{y}-12-31", y, "a", f"{y+1}-02-01", "FY", "10-K")
        for y in range(2019, 2026)
    ]
    cf = F.companyfacts(concepts_usgaap={"Revenues": F.usd_concept(facts)})
    hist = T.annual_history(cf, ["Revenues"], n_years=5, unit="USD")
    assert len(hist) == 5
    assert [a.fy_end.year for a in hist] == [2025, 2024, 2023, 2022, 2021]


# --- source-form filtering (proxy-statement pollution) ----------------------
# companyfacts aggregates XBRL from every filing type an issuer submits. Since
# the SEC's pay-versus-performance rule, DEF 14A proxies carry us-gaap-tagged
# figures that are NOT financial-statement values. Unfiltered, one of those can
# win freshest-period selection and be stitched into a real metric.

def test_extract_facts_drops_proxy_statement_facts():
    facts = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1", "10-Q"),
        F.fact("2025-01-01", "2025-03-31", 999, "p", "2026-04-01", "Q1", "DEF 14A"),
    ]
    cf = F.companyfacts(concepts_usgaap={"NetIncomeLoss": F.usd_concept(facts)})
    kept = T.extract_facts(cf, "NetIncomeLoss")
    assert [f.val for f in kept] == [100]
    assert all(f.form != "DEF 14A" for f in kept)


def test_proxy_fact_cannot_win_freshest_selection():
    """The failure mode this filter exists to prevent: a later-filed proxy
    fact outranking the real 10-Q figure for the same period, because
    de-duplication prefers the most recently FILED value."""
    facts = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1", "10-Q"),
        F.fact("2025-01-01", "2025-03-31", 5, "p", "2026-05-01", "Q1", "DEF 14A"),
    ]
    cf = F.companyfacts(concepts_usgaap={"NetIncomeLoss": F.usd_concept(facts)})
    kept, _, _ = T.dedup_prefer_latest_filed(T.extract_facts(cf, "NetIncomeLoss"))
    assert [f.val for f in kept] == [100], "proxy fact must never supersede the 10-Q"


def test_8k_facts_are_excluded_as_preliminary():
    facts = [F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1", "8-K")]
    cf = F.companyfacts(concepts_usgaap={"Revenues": F.usd_concept(facts)})
    assert T.extract_facts(cf, "Revenues") == []


def test_amendments_are_kept():
    for form in ("10-K/A", "10-Q/A"):
        facts = [F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1", form)]
        cf = F.companyfacts(concepts_usgaap={"Revenues": F.usd_concept(facts)})
        assert len(T.extract_facts(cf, "Revenues")) == 1, form


def test_fact_with_no_form_is_kept():
    """Absence of evidence is not evidence of contamination: SEC payloads
    sometimes omit `form`, and dropping those would discard real data."""
    f = {"start": "2025-01-01", "end": "2025-03-31", "val": 100,
         "accn": "a", "filed": "2026-02-01", "fp": "Q1"}
    cf = F.companyfacts(concepts_usgaap={"Revenues": F.usd_concept([f])})
    assert len(T.extract_facts(cf, "Revenues")) == 1


def test_periodic_reports_only_false_returns_everything():
    facts = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1", "10-Q"),
        F.fact("2025-01-01", "2025-03-31", 999, "p", "2026-04-01", "Q1", "DEF 14A"),
    ]
    cf = F.companyfacts(concepts_usgaap={"NetIncomeLoss": F.usd_concept(facts)})
    assert len(T.extract_facts(cf, "NetIncomeLoss", periodic_reports_only=False)) == 2


def test_count_non_statement_facts_reports_dropped_forms():
    facts = [
        F.fact("2025-01-01", "2025-03-31", 100, "a", "2026-02-01", "Q1", "10-Q"),
        F.fact("2024-01-01", "2024-12-31", 999, "p", "2026-04-01", "FY", "DEF 14A"),
        F.fact("2023-01-01", "2023-12-31", 888, "p", "2026-04-01", "FY", "DEF 14A"),
    ]
    cf = F.companyfacts(concepts_usgaap={"NetIncomeLoss": F.usd_concept(facts)})
    assert T.count_non_statement_facts(cf, "NetIncomeLoss") == {"DEF 14A": 2}


def test_count_non_statement_facts_empty_when_clean():
    cf = F.companyfacts(concepts_usgaap={"Revenues": F.four_discrete_quarters()})
    assert T.count_non_statement_facts(cf, "Revenues") == {}
