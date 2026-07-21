"""us-gaap / dei concept priority lists for each line item the screen needs.

Every list is ordered by preference. `stitch_ttm_multi` / `latest_instant` /
`annual_history` try them in order but SELECT THE FRESHEST covering concept
(newest period end), so a company that migrated concepts mid-history (e.g.
`Revenues` -> `RevenueFromContractWithCustomerExcludingAssessedTax` after
ASC 606) is measured on the tag that actually carries current data. The order
below therefore only breaks ties at the same period end; it is not a
"use-this-first-regardless" rule.

These mappings are ASSUMPTIONS (which tag means "revenue", which tags sum to
"total debt", etc.). They are documented in methodology.md and were chosen by
inspecting the real cached companyfacts of five food/beverage names
(FIZZ, SMPL, JJSF, CENT, HAIN) plus SEC's standard-taxonomy definitions —
NOT by fitting to any target output. Where a choice could change a metric
(total-debt composition, EBIT vs. operating income, cash-only vs.
cash+investments) it is called out in methodology.md's assumptions list.
"""

from __future__ import annotations

# --- income statement (duration / flow) ------------------------------------
REVENUE = [
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueNet",
]

# Cost of revenue — used ONLY for the D3 gross-margin fallback
# (Revenue - CostOfRevenue) when GrossProfit is not filed.
COST_OF_REVENUE = [
    "CostOfRevenue",
    "CostOfGoodsAndServicesSold",
    "CostOfGoodsSold",
]

GROSS_PROFIT = ["GrossProfit"]

NET_INCOME = ["NetIncomeLoss"]

DILUTED_EPS = ["EarningsPerShareDiluted"]

OPERATING_INCOME = ["OperatingIncomeLoss"]  # our EBIT proxy (see methodology)

DEPR_AMORT = [
    "DepreciationDepletionAndAmortization",
    "DepreciationAmortizationAndAccretionNet",
    "DepreciationAndAmortization",
    # Post-reconciliation amendment (2026-07-08, fix 3 / DEMO case): some filers
    # (no separate amortization line, or amortization immaterial) tag D&A under
    # the bare `Depreciation` concept instead of a combined D&A concept. Lowest
    # priority: only used when none of the combined D&A concepts above resolve.
    "Depreciation",
]

INTEREST_EXPENSE = [
    "InterestExpense",
    "InterestExpenseNonoperating",
    "InterestAndDebtExpense",
    # Net interest line (income netted against expense). Lower priority: only
    # used when no gross interest-expense tag is filed (e.g. HAIN). A negative
    # value means net interest INCOME — interest_coverage flags that case.
    "InterestIncomeExpenseNet",
    "InterestExpenseNet",
]

# Post-reconciliation amendment (2026-07-08, fix 1 / HAIN case): the net-interest
# concepts above are CREDIT-BALANCE tags (income netted against expense) —
# XBRL convention reports a net EXPENSE as a NEGATIVE value under these tags
# (HAIN: -51,412 computed vs filed net expense 51,253). The pure-expense tags
# (InterestExpense, InterestExpenseNonoperating, InterestAndDebtExpense,
# InterestAndDebtExpenseTotal) are debit-balance and are NOT negated. When a
# concept in this set resolves the interest-expense slot, its value is negated
# to expense convention (see src/metrics/library.py `_interest_expense_bundle`)
# and a note is attached; interest_coverage consumes the corrected sign.
INTEREST_CREDIT_BALANCE_CONCEPTS = {
    "InterestIncomeExpenseNet",
    "InterestExpenseNet",
}

INCOME_TAX_EXPENSE = ["IncomeTaxExpenseBenefit"]

PRETAX_INCOME = [
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
]

# --- cash-flow (duration / flow) -------------------------------------------
CFO = [
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
]

CAPEX = [
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets",
    "PaymentsToAcquireOtherPropertyPlantAndEquipment",
    "PaymentsForCapitalImprovements",
    "PaymentsToAcquireMachineryAndEquipment",
]

# --- balance sheet (instant) -----------------------------------------------
# Total debt = long-term (noncurrent) + current portion of long-term debt +
# explicit short-term borrowings. Excludes operating/finance lease
# liabilities by design (post-ASC-842 comparability). If a filer reports a
# single combined `LongTermDebt` we use that in place of the noncurrent+current
# split. See methodology.md assumption A-DEBT.
#
# Post-reconciliation amendment (2026-07-08, fix 2 / HAIN case): HAIN stopped
# filing the pure `LongTermDebtNoncurrent`/`LongTermDebtCurrent` tags after
# FY2023 and now reports combined debt+finance-lease concepts
# (`LongTermDebtAndCapitalLeaseObligations{,Current}`). Without a fallback the
# pure tags resolve to a >2-year-stale value (HAIN EV overstated ~$280M). Each
# lease-inclusive fallback is appended AFTER the pure-debt tag (lower
# priority: `latest_instant`/`stitch`-style freshest-covering-concept selection
# still prefers the pure tag when it is itself fresh) and is a DOCUMENTED
# DEVIATION from the A-DEBT ex-lease definition — total debt computed via one
# of these concepts "may include finance leases" (flagged on the affected row,
# see src/metrics/library.py `total_debt`). See methodology.md A-DEBT.
DEBT_LONGTERM_NONCURRENT = ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"]
DEBT_LONGTERM_CURRENT = ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"]
DEBT_SHORTTERM = ["ShortTermBorrowings", "DebtCurrent"]
DEBT_COMBINED = ["LongTermDebt", "DebtLongtermAndShorttermCombinedAmount"]

# Concepts whose value "may include finance lease obligations" — a documented
# deviation from the ex-lease A-DEBT definition when they are the tag that
# actually resolves a debt slot (fix 2).
DEBT_MAY_INCLUDE_LEASES = {
    "LongTermDebtAndCapitalLeaseObligations",
    "LongTermDebtAndCapitalLeaseObligationsCurrent",
}

# Every debt-instant concept this screen recognizes, across all slots — used
# by fix 4 (A-DEBT2) to determine whether a name has EVER filed ANY debt
# instant tag across its whole companyfacts history (as opposed to merely the
# most recent/staleness-filtered period). Order does not matter here.
ALL_DEBT_CONCEPTS = sorted(set(
    DEBT_LONGTERM_NONCURRENT + DEBT_LONGTERM_CURRENT + DEBT_SHORTTERM + DEBT_COMBINED
))

CASH = ["CashAndCashEquivalentsAtCarryingValue"]

STOCKHOLDERS_EQUITY = [
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
]

# --- dei (rescue-set shares) ------------------------------------------------
SHARES_OUTSTANDING_DEI = ["EntityCommonStockSharesOutstanding"]
